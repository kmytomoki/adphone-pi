# -*- coding: utf-8 -*-
"""
mesh/explog.py  ―  実験用の構造化ログ（JSONL, docs/research/experiment_plan.md §5）

送信側・中継側・受信側のイベントを、メッセージの ID と時刻で結びつけられる形で残す。
環境変数 ADREN_EXPLOG_DIR があるときだけ有効（なければ ExpLog.from_env() は None を返し、
何も書かない）:

    ADREN_EXPLOG_DIR=/home/pi/explog ADREN_EXPLOG_RUN=E1-T2-M2-r01 python3 mesh_node.py

ファイル: <ADREN_EXPLOG_DIR>/<run_id>/<ノードのアドレス>.jsonl（1 行 1 イベント）。
同じ run_id でプロセスを起動し直したときは追記し、新しい "header" 行から seq が 0 に戻る。

記録するもの・しないもの:
    - 送受信: パケットのヘッダの項目（種類・送信元・宛先・ID・試行回数・断片・ホップ・経路）だけ。
      生のバイト列・暗号文は残さない
    - 宛先に届いたメッセージ: 実験 ID（本文の先頭が "EX" のとき）と長さだけ。本文は残さない
      （実証・訓練で本物の連絡が流れることがあるため）
    - Router の内部の判断（中継の取りやめ・区間の再送・リンクの失敗・送信予算での中継停止）は
      Router を変えずに取れないので、RouterStats の値と前回からの差分を定期的に残す（"stats"）
    - setting.ini は残すが group_key_hex の値は伏せる

ログの書き込みで例外が起きても無線のループは止めない（そのロガーを止めて警告を 1 回出す）。
"""
from __future__ import annotations

import functools
import json
import logging
import os
import platform
import re
import struct
import subprocess
import sys
import threading
import time
from collections import OrderedDict
from typing import Callable

from . import packet as P
from .airtime import lora_airtime
from .core import Delivery, MessageKey, TxMeta
from .store import Store

log = logging.getLogger("mesh.explog")

FORMAT_VERSION = 1
ENV_DIR = "ADREN_EXPLOG_DIR"
ENV_RUN = "ADREN_EXPLOG_RUN"

_E220_OVERHEAD = 7 + 3          # 外層フレーム + Fixed Mode ヘッダ（mesh/router.py と同じ）
_MAX_BYTES = 200 * 1024 * 1024  # これを超えたら書くのをやめる
_FSYNC_SEC = 30.0
_STATS_SEC = 60.0
_SEEN_MAX = 4096

# ── 実験 ID（本文の先頭 10 バイト） ─────────────────────────
# b"EX" + 試行番号(2B) + 送信元(2B) + 連番(4B)。送信箱の送り直しで msg_id が変わっても、
# 同じメッセージとして追えるようにする（シミュレータ・実験用ノードで共通）
EXP_MAGIC = b"EX"
_EXP = struct.Struct("!2sHHI")
EXP_ID_LEN = _EXP.size


def exp_payload(run_no: int, src: int, seq: int, body: bytes) -> bytes:
    """body の先頭 EXP_ID_LEN バイトを実験 ID で置き換える（長さは変えない）。"""
    if len(body) < EXP_ID_LEN:
        raise ValueError("本文が短すぎて実験 ID を埋め込めません（{} バイト以上）".format(EXP_ID_LEN))
    return _EXP.pack(EXP_MAGIC, run_no & 0xFFFF, src & 0xFFFF, seq & 0xFFFFFFFF) + body[EXP_ID_LEN:]


def parse_exp_id(payload: bytes) -> tuple[int, int, int] | None:
    """本文から (試行番号, 送信元, 連番) を取り出す。実験 ID がなければ None。"""
    if len(payload) < EXP_ID_LEN or payload[:2] != EXP_MAGIC:
        return None
    _, run_no, src, seq = _EXP.unpack_from(payload)
    return run_no, src, seq


def redact_setting(text: str) -> str:
    """setting.ini の全文から group_key_hex の値を伏せる。"""
    return re.sub(r"(?mi)^(\s*group_key_hex\s*=).*$", r"\1<redacted>", text)


@functools.lru_cache(maxsize=1)
def _git_rev() -> str | None:
    try:
        out = subprocess.run(["git", "-C", os.path.dirname(os.path.abspath(__file__)),
                              "rev-parse", "--short", "HEAD"],
                             capture_output=True, text=True, timeout=2)
        return out.stdout.strip() or None
    except Exception:
        return None


def _pkt_fields(raw: bytes) -> dict:
    """v2 パケットのヘッダの項目。読めなければ {"decoded": False}。"""
    try:
        p = P.Packet.decode(raw)
    except Exception:
        return {"decoded": False}
    return {"type": p.type, "src": p.src, "dest": p.dest, "msg_id": p.msg_id,
            "attempt": p.attempt, "frag": p.frag_index, "frags": p.frag_total,
            "hop_limit": p.hop_limit, "hop_start": p.hop_start, "hops_taken": p.hops_taken,
            "last_hop": p.last_hop, "path": list(p.path), "flags": p.flags,
            "direct": p.is_direct, "_key": p.dedup_key}


class ExpLog:
    def __init__(self, path: str, node: int, run_id: str, sf: int = 7, bw_hz: int = 125_000,
                 wall: Callable[[], float] = time.time, mono: Callable[[], float] = time.monotonic,
                 airtime: Callable[[int], float] | None = None, **header):
        self.path = path
        self.node = node
        self.run_id = run_id
        self._wall, self._mono = wall, mono
        self._airtime = airtime or (lambda n: lora_airtime(n + _E220_OVERHEAD, sf, bw_hz))
        self._lock = threading.Lock()
        self._seq = 0
        self._enabled = True
        self._seen: OrderedDict[tuple, None] = OrderedDict()
        self._last_stats: dict[str, int] = {}
        self._last_fsync = mono()
        self._router = None
        d = os.path.dirname(os.path.abspath(path))
        os.makedirs(d, exist_ok=True)
        self._f = open(path, "a", encoding="utf-8")
        self._write("header", git_rev=_git_rev(), os=platform.platform(),
                    python=sys.version.split()[0], pid=os.getpid(), sf=sf, bw_hz=bw_hz,
                    clock_offset_ms=None, **header)
        self._write("run_start")

    @classmethod
    def from_env(cls, node: int, env: dict | None = None, **kw) -> "ExpLog | None":
        """ADREN_EXPLOG_DIR があれば ExpLog を作る。なければ None（何も書かない）。"""
        env = os.environ if env is None else env
        base = env.get(ENV_DIR)
        if not base:
            return None
        run_id = env.get(ENV_RUN) or "adhoc-" + time.strftime("%Y%m%d-%H%M%S")
        return cls(os.path.join(base, run_id, "{}.jsonl".format(node)), node, run_id, **kw)

    @classmethod
    def for_config(cls, mc, config_path: str, program: str, env: dict | None = None) -> "ExpLog | None":
        """mesh/config.py の MeshConfig から（実機の mesh_node.py・ブリッジ用）。無効なら None。"""
        try:
            with open(config_path, encoding="utf-8") as f:
                setting = redact_setting(f.read())
        except OSError:
            setting = None
        return cls.from_env(mc.address, env=env, sf=mc.sf, bw_hz=mc.bw_hz, program=program,
                            routing=mc.routing, role=mc.role, config_path=config_path,
                            setting_ini=setting)

    @property
    def enabled(self) -> bool:
        return self._enabled

    # ── 書き込み ────────────────────────────────────────────
    def _write(self, event: str, **fields) -> None:
        if not self._enabled:
            return
        try:
            with self._lock:
                rec = {"v": FORMAT_VERSION, "run_id": self.run_id, "node": self.node,
                       "seq": self._seq, "t_wall": self._wall(), "t_mono": self._mono(),
                       "event": event, **fields}
                self._f.write(json.dumps(rec, ensure_ascii=False, default=_json_default) + "\n")
                self._f.flush()
                self._seq += 1
                now = self._mono()
                if now - self._last_fsync >= _FSYNC_SEC:
                    os.fsync(self._f.fileno())
                    self._last_fsync = now
                if self._f.tell() > _MAX_BYTES:
                    self._disable("ファイルが {} MB を超えたので書くのをやめます".format(_MAX_BYTES >> 20))
        except Exception as e:      # ログのせいで無線のループを止めない
            self._disable("書き込みに失敗したのでログを止めます: {}".format(e))

    def _disable(self, why: str) -> None:
        if self._enabled:
            self._enabled = False
            log.warning("[EXPLOG] %s（%s）", why, self.path)

    # ── イベント ────────────────────────────────────────────
    def tx(self, pkt: bytes, meta: TxMeta) -> None:
        f = _pkt_fields(pkt)
        f.pop("_key", None)
        key = meta.key
        self._write("tx", kind=meta.kind, key_src=key.src if key else None,
                    key_msg_id=key.msg_id if key else None, len=len(pkt),
                    airtime_est=self._airtime(len(pkt)), **f)

    def rx(self, pkt: bytes, rssi: int | None, dropped: bool = False, cut: str | None = None) -> None:
        """受信。dropped=True は論理的な遮断（mesh/linkfilter.py）で捨てたもの（cut に理由）。

        捨てたパケットは「見た」扱いにしない（あとで本当に届いた同じパケットを初回として記録するため）。
        """
        f = _pkt_fields(pkt)
        if not f.get("decoded", True):
            self._write("rx_bad", len=len(pkt), rssi=rssi, dropped=dropped)
            return
        key = f.pop("_key")
        first = key not in self._seen
        if first and not dropped:
            self._seen[key] = None
            if len(self._seen) > _SEEN_MAX:
                self._seen.popitem(last=False)
        extra = {"cut": cut} if dropped else {}
        self._write("rx", len=len(pkt), rssi=rssi, first_seen=first, dropped=dropped, **extra, **f)

    def deliver(self, d: Delivery) -> None:
        exp = parse_exp_id(d.payload)
        self._write("deliver", src=d.src, dest=d.dest, msg_id=d.msg_id, hops=d.hops,
                    len=len(d.payload), exp_id=list(exp) if exp else None)

    def router_event(self, name: str, info: dict) -> None:
        self._write("router_event", name=name, info=info)

    def submit(self, exp_id: tuple[int, int, int] | None, dest: int, key: MessageKey | None,
               resend: bool = False) -> None:
        """実験用ノードがメッセージを出した（exp_id とメッシュの鍵の対応を残す）。

        resend=True は送信箱の送り直し（同じ exp_id が新しい msg_id で出た）。
        """
        self._write("submit", exp_id=list(exp_id) if exp_id else None, dest=dest,
                    key_src=key.src if key else None, key_msg_id=key.msg_id if key else None,
                    resend=resend)

    def note(self, event: str, **fields) -> None:
        """実験用ノードなど、呼び出し側が決めるイベント（ready / schedule / skipped など）。"""
        self._write(event, **fields)

    def outbox(self, op: str, row_id: int | None, **fields) -> None:
        self._write("outbox", op=op, row_id=row_id, **fields)

    def stats(self, router) -> None:
        st = getattr(router, "stats", None)
        if st is None:
            return
        cur = {k: v for k, v in vars(st).items() if isinstance(v, int)}
        delta = {k: v - self._last_stats.get(k, 0) for k, v in cur.items()
                 if v != self._last_stats.get(k, 0)}
        self._last_stats = cur
        self._write("stats", values=cur, delta=delta)

    def wrap_event(self, on_event: Callable[[str, dict], None] | None) -> Callable[[str, dict], None]:
        """Router の on_event を包む（ログを書いてから元の関数を呼ぶ）。"""
        def wrapped(event: str, info: dict) -> None:
            self.router_event(event, info)
            if on_event is not None:
                on_event(event, info)
        return wrapped

    def attach(self, node, **info) -> None:
        """RealtimeNode / SimNode に載せた後に呼ぶ。Router の情報を残し、定期的に stats を書く。"""
        self._router = node.router
        r = node.router
        self._write("router", name=getattr(r, "name", type(r).__name__),
                    role=getattr(r, "role", None), hop_limit=getattr(r, "hop_limit", None),
                    fingerprint=getattr(getattr(r, "identity", None), "fingerprint", None), **info)

        def tick():
            self.stats(node.router)
            node.call_later(_STATS_SEC, tick)
        node.call_later(_STATS_SEC, tick)

    def close(self) -> None:
        if self._router is not None:
            self.stats(self._router)
        self._write("run_end")
        try:
            with self._lock:
                self._f.flush()
                os.fsync(self._f.fileno())
                self._f.close()
        except Exception:
            pass
        self._enabled = False


def _json_default(o):
    if isinstance(o, (bytes, bytearray)):
        return o.hex()
    if isinstance(o, (set, frozenset, tuple)):
        return list(o)
    return str(o)


class LoggingStore(Store):
    """送信箱・受信箱の変化を ExpLog に残す Store（MeshGateway は変えずに差し替えるだけ）。"""

    def __init__(self, explog: ExpLog, *args, **kw):
        super().__init__(*args, **kw)
        self.explog = explog
        self._exp_by_row: dict[int, tuple[int, int, int] | None] = {}

    def _exp_of(self, row_id: int) -> tuple[int, int, int] | None:
        if row_id not in self._exp_by_row:
            row = self.db.execute("SELECT payload FROM outbox WHERE id = ?", (row_id,)).fetchone()
            self._exp_by_row[row_id] = parse_exp_id(row[0]) if row else None
        return self._exp_by_row[row_id]

    def add_outbox(self, client_id, app_msg_id, dest, payload, now, app_mid=None) -> int:
        row_id = super().add_outbox(client_id, app_msg_id, dest, payload, now, app_mid=app_mid)
        exp = self._exp_by_row[row_id] = parse_exp_id(payload)
        self.explog.outbox("add", row_id, dest=dest, app_msg_id=app_msg_id, len=len(payload),
                           exp_id=list(exp) if exp else None)
        return row_id

    def update_outbox(self, row_id: int, now: float, **fields) -> None:
        super().update_outbox(row_id, now, **fields)
        exp = self._exp_of(row_id)
        self.explog.outbox("update", row_id, exp_id=list(exp) if exp else None, **fields)

    def add_inbox(self, src, dest, mesh_msg_id, payload, now, app_mid=None):
        seq = super().add_inbox(src, dest, mesh_msg_id, payload, now, app_mid=app_mid)
        exp = parse_exp_id(payload)
        self.explog.outbox("inbox", None, src=src, dest=dest, mesh_msg_id=mesh_msg_id,
                           inbox_seq=seq, duplicate=seq is None, exp_id=list(exp) if exp else None)
        return seq

    def recover(self, now: float) -> None:
        super().recover(now)
        self.explog.outbox("recover", None)
