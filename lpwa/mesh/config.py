# -*- coding: utf-8 -*-
"""
mesh/config.py  ―  setting.ini から v2 ルーターを組み立てる

setting.ini [E220-900JP] で使うキー:
    own_address           自ノードのアドレス（必須）
    hop_limit             中継回数の上限（既定 3 = 最大 4 ホップ）
    role                  CLIENT / ROUTER / CLIENT_MUTE（既定 CLIENT）
    node_name             ANNOUNCE で名乗る名前（UTF-8 で 16 バイトまで）
    announce_interval_sec 定期 ANNOUNCE の間隔（既定 900）
    group_key_hex         グループ鍵（64 桁 hex）。空ならブロードキャストを送れない
    group_key_id          グループ鍵の世代（0〜255）
    sf / bw               E220 の拡散率 / 帯域（kHz）。中継の待ち時間の計算に使う
    routing               routed（既定。ACK・経路学習・DIRECT。Phase 4）/ flood（管理型フラッディングのみ。Phase 3）
    airtime_budget_sec    1 時間あたりの送信時間の上限（秒, 既定 360 は仮の値）。80% を超えたら中継を控える
    airtime_cap_mode      legacy（既定。上の「中継を控える」だけ。routing=flood では上限なし）/
                          priority（すべての送信に上限をかけ、ACK を最後まで残す。mesh/airtime_cap.py）
    state_dir             鍵ファイルと NodeDB の置き場所（既定: setting.ini と同じ場所の state/）
    msg_dedup             on にすると、送り直しでも同じメッセージと分かる ID を付けて送る（既定 off。
                          受け取る側は設定によらず ID を見て重複を捨てる。全ノードを更新してから on にする。
                          docs/research/routing_revision_proposals.md R2）
    resend_on_recovery    on にすると、再送待ちの宛先の電波を聞いたら送り直しを前倒しする（既定 off。同 R1）

アプリから変えた設定（いまは hop_limit だけ）は state_dir/overrides.json に残し、起動時に
apply_overrides() で setting.ini の値より優先する。setting.ini の値に戻すとファイルから消える。
"""
from __future__ import annotations

import configparser
import json
import logging
import os
from dataclasses import dataclass
from typing import Callable

from . import packet as P
from .airtime_cap import CAP_MODES
from .identity import ROLES, Identity, load_group_key
from .nodedb import NodeDB
from .reliable import ReliableRouter
from .router import ManagedFloodRouter

log = logging.getLogger("mesh.config")

ROUTING = ("routed", "flood")

SECTION = "E220-900JP"

OVERRIDES_FILE = "overrides.json"


@dataclass
class MeshConfig:
    address: int
    hop_limit: int = 3
    role: str = "CLIENT"
    node_name: str = ""
    announce_interval: float = 900.0
    group_key: bytes | None = None
    group_key_id: int = 0
    sf: int = 7
    bw_hz: int = 125_000
    state_dir: str = "state"
    routing: str = "routed"
    airtime_budget: float = 360.0
    airtime_cap_mode: str = "legacy"
    msg_dedup: bool = False
    resend_on_recovery: bool = False

    @property
    def identity_path(self) -> str:
        return os.path.join(self.state_dir, "identity.key")

    @property
    def nodedb_path(self) -> str:
        return os.path.join(self.state_dir, "nodedb.json")


_TRUE = ("1", "true", "on", "yes")
_FALSE = ("", "0", "false", "off", "no")


def _flag(value: str, key: str) -> bool:
    """on/off の値。行末のコメント（# ・ ;）は無視する（lpwa.sh と同じ書き方を許すため）。"""
    v = value.split("#", 1)[0].split(";", 1)[0].strip().lower()
    if v in _TRUE:
        return True
    if v in _FALSE:
        return False
    raise ValueError("{} は on / off のどちらか（現在 {}）".format(key, value))


def load_mesh_config(cfg: configparser.ConfigParser, config_path: str) -> MeshConfig:
    g = lambda key, default: cfg.get(SECTION, key, fallback=default)  # noqa: E731
    role = g("role", "CLIENT").strip().upper()
    if role not in ROLES:
        raise ValueError("role は {} のいずれか（現在 {}）".format("/".join(ROLES), role))
    routing = g("routing", "routed").strip().lower()
    if routing not in ROUTING:
        raise ValueError("routing は {} のいずれか（現在 {}）".format("/".join(ROUTING), routing))
    cap_mode = g("airtime_cap_mode", "legacy").strip().lower()
    if cap_mode not in CAP_MODES:
        raise ValueError("airtime_cap_mode は {} のいずれか（現在 {}）".format("/".join(CAP_MODES), cap_mode))
    gk = load_group_key(g("group_key_hex", ""), int(g("group_key_id", "0")))
    state_dir = g("state_dir", "").strip() or os.path.join(
        os.path.dirname(os.path.abspath(config_path)), "state")
    return MeshConfig(
        address=int(cfg.get(SECTION, "own_address")),
        hop_limit=int(g("hop_limit", "3")),
        role=role,
        node_name=g("node_name", "").strip(),
        announce_interval=float(g("announce_interval_sec", "900")),
        group_key=gk[0] if gk else None,
        group_key_id=gk[1] if gk else 0,
        sf=int(g("sf", "7")),
        bw_hz=int(float(g("bw", "125")) * 1000),
        state_dir=state_dir,
        routing=routing,
        airtime_budget=float(g("airtime_budget_sec", "360")),
        airtime_cap_mode=cap_mode,
        msg_dedup=_flag(g("msg_dedup", "off"), "msg_dedup"),
        resend_on_recovery=_flag(g("resend_on_recovery", "off"), "resend_on_recovery"),
    )


def _overrides_path(state_dir: str) -> str:
    return os.path.join(state_dir, OVERRIDES_FILE)


def load_overrides(state_dir: str) -> dict:
    """アプリから変えた設定。ファイルがない・読めないときは空。"""
    try:
        with open(_overrides_path(state_dir), encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as e:
        log.warning("%s を読めない（setting.ini の値を使う）: %s", OVERRIDES_FILE, e)
        return {}


def save_hop_override(state_dir: str, hop_limit: int | None) -> None:
    """hop_limit を残す。None なら消す（setting.ini の値に戻す）。書き込みは置き換えで行う。"""
    data = load_overrides(state_dir)
    if hop_limit is None:
        data.pop("hop_limit", None)
    else:
        data["hop_limit"] = int(hop_limit)
    os.makedirs(state_dir, exist_ok=True)
    path = _overrides_path(state_dir)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)
    os.replace(tmp, path)


def apply_overrides(mc: MeshConfig) -> int:
    """overrides.json の値を mc に反映する（ルーターを作る前に呼ぶ）。setting.ini の hop_limit を返す。"""
    ini_hop = mc.hop_limit
    hop = load_overrides(mc.state_dir).get("hop_limit")
    if isinstance(hop, int) and 0 <= hop <= P.MAX_HOP_LIMIT:
        mc.hop_limit = hop
    elif hop is not None:
        log.warning("%s の hop_limit=%r は使えない（setting.ini の %d を使う）", OVERRIDES_FILE, hop, ini_hop)
    return ini_hop


def make_router_factory(mc: MeshConfig, on_event: Callable[[str, dict], None] | None = None):
    """(router_factory, identity, nodedb) を返す。鍵ファイルがなければ作る。"""
    identity = Identity.load_or_create(mc.identity_path)
    nodedb = NodeDB(mc.nodedb_path)

    common = dict(identity=identity, nodedb=nodedb, role=mc.role, hop_limit=mc.hop_limit,
                  group_key=mc.group_key, group_key_id=mc.group_key_id, node_name=mc.node_name,
                  announce_interval=mc.announce_interval, sf=mc.sf, bw_hz=mc.bw_hz,
                  airtime_budget=mc.airtime_budget, airtime_cap_mode=mc.airtime_cap_mode,
                  on_event=on_event)

    def factory(ctx):
        if mc.routing == "flood":
            return ManagedFloodRouter(ctx, **common)
        return ReliableRouter(ctx, **common)

    return factory, identity, nodedb
