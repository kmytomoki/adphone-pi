#!/usr/bin/env python3
from __future__ import annotations
"""
adphone_ble_lpwa_bridge.py — Raspberry Pi 4 BLEサーバー

依存:
    pip install bless          # Raspberry Pi OS 64-bit + Python 3.11 で利用可能 (piwheels で 0.3.0 提供)

事前準備:
    通常は不要。接続が繰り返し失敗する場合のみ ble_reset.sh を実行すること。
    毎回実行するとボンディング不一致を引き起こす可能性がある。
        sudo ./ble_reset.sh

動作概要:
    - BLE Peripheral として "Adphone-<node_name>"（例: Adphone-pi4）という名前で広告
      （スマホは接続する前にどのノードか分かる。node_name が空なら番号 = 自ノードアドレス）
    - Android(Central) からの接続を複数同時受け付け
    - TX_CHAR_UUID への Write をメッシュのゲートウェイへ渡し、スマホへの通知は RX_CHAR_UUID で行う
    - 接続・切断のたびに META_CHAR_UUID へ接続台数(1バイト)を Notify

BLE（v2）:
    スマホとは BLE プロトコル v2（lpwa/mesh/bleproto.py）でやり取りする。処理は lpwa/mesh/gateway.py。
    受信したメッセージは受信箱（state/store.db）に残し、再接続したスマホが取りこぼしを回収できる。
    スマホが送ったメッセージには配送状態（受付・送信済み・中継された・届いた・再送待ち・届かず）を返し、
    届かなかったものは送信箱に残して後で送り直す（蓄積転送）。
    旧アプリの UTF-8 の生テキストも受け付ける（送信先 TARGET_ADDRESS へ送るだけ。エコーはしない）。

LPWA:
    lpwa/mesh/ の v2 メッシュで送る（ルーティングは docs/routing_current.md）。
    設定は setting.ini（hop_limit / role / node_name / group_key_hex など。mesh/config.py 参照）。
    送信先 TARGET_ADDRESS が 0xFFFF ならグループ鍵でブロードキャスト、それ以外はその相手へ暗号化して送る。
    旧方式（v1: adhoc / adhoc_crypto、--legacy）は 2026-12 に削除した。

UUIDs (ble2.ts と完全一致):
    SERVICE_UUID   : ad000001-ad00-ad00-ad00-ad0000000001
    TX_CHAR_UUID   : ad000001-ad00-ad00-ad00-ad0000000002  (Write)
    RX_CHAR_UUID   : ad000001-ad00-ad00-ad00-ad0000000003  (Notify)
    META_CHAR_UUID : ad000001-ad00-ad00-ad00-ad0000000004  (Notify)
"""

import argparse
import asyncio
import configparser
import logging
import os
import subprocess
import sys
import threading
from typing import Any

# ─── LPWA ヘルパーのインポート ─────────────────────────────────────────────────
# lora_e220_b.py と mesh/ は ../lpwa/ にある
_LPWA_DIR = os.path.join(os.path.dirname(__file__), '..', 'lpwa')
sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, _LPWA_DIR)
try:
    import lora_e220_b         # モジュール参照（アドレスのオーバーライドに使用）
except ImportError as _lpwa_import_err:
    sys.exit(
        f"[ERROR] LPWA モジュールをインポートできません: {_lpwa_import_err}\n"
        "このスクリプトは lpwa/ と同じ Raspberry Pi 上で実行してください。"
    )

from bless import (  # type: ignore[import]
    BlessServer,
    GATTCharacteristicProperties as BlessGATTCharacteristicProperties,
    GATTAttributePermissions as BlessGATTCharacteristicPermissions,
)

# ─── ログ設定 ──────────────────────────────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger(__name__)

# ─── UUID 定義 ─────────────────────────────────────────────────────────────────
SERVICE_UUID   = "ad000001-ad00-ad00-ad00-ad0000000001"
TX_CHAR_UUID   = "ad000001-ad00-ad00-ad00-ad0000000002"
RX_CHAR_UUID   = "ad000001-ad00-ad00-ad00-ad0000000003"
META_CHAR_UUID = "ad000001-ad00-ad00-ad00-ad0000000004"

# ─── グローバル状態 ────────────────────────────────────────────────────────────
connected_devices: set[str] = set()
_notified_count: int = 0   # 最後に Notify した接続台数
server: BlessServer | None = None

# ─── メッシュ（mesh/）との連携 ──────────────────────────────────────────────────
_loop: asyncio.AbstractEventLoop | None = None
_mesh_node = None                                # mesh.realtime.RealtimeNode
_gateway = None                                  # mesh.gateway.MeshGateway
_ble_out: asyncio.Queue | None = None            # スマホへ通知するチャンク
_BLE_NOTIFY_GAP_SEC = 0.02                       # 通知の間隔（スマホ側の取りこぼしを防ぐ）
_mesh_stop = threading.Event()


# ─── BLE の広告名 ─────────────────────────────────────────────────────────────
# スマホ（lib/ble2.ts）は "Adphone" を含む名前を ADREN ノードとみなし、"Adphone-" の後ろをノード名として表示する
_BLE_NAME_PREFIX = "Adphone"
_NODE_NAME_MAX = 16   # ANNOUNCE の名前（mesh/identity.py）と同じ。スキャン応答 31 バイトに収まる


def _ble_name() -> str:
    """広告する名前: Adphone-<node_name>。node_name が空なら番号（自ノードアドレス）を使う。"""
    cfg = lora_e220_b.load_config_parser()
    name = cfg.get(lora_e220_b.CONFIG_SECTION, "node_name", fallback="").strip()
    # 長すぎるときは UTF-8 の文字の途中で切らないようにする（不正な UTF-8 は D-Bus が受け付けない）
    name = name.encode("utf-8")[:_NODE_NAME_MAX].decode("utf-8", errors="ignore").strip()
    return "{}-{}".format(_BLE_NAME_PREFIX, name or lora_e220_b.SELF_ADDRESS)


# ─── BlueZ から BLE (LE) 接続数を非同期で取得 ────────────────────────────────
async def _get_le_connection_count() -> int:
    """hcitool con で LE 接続中のデバイス数を返す。
    Classic BT（キーボード・マウス・オーディオ等）は除外する。失敗時は 0。
    run_in_executor で実行することでイベントループのブロックを防ぐ。
    """
    loop = asyncio.get_running_loop()
    try:
        out = await loop.run_in_executor(
            None,
            lambda: subprocess.check_output(["hcitool", "con"], timeout=2).decode(),
        )
        # "> LE ..." 行のみカウント（Classic BT の "> ACL ..." 行を除外）
        return sum(
            1 for line in out.splitlines()
            if line.strip().startswith(">") and " LE " in line
        )
    except Exception:
        return 0


# ─── 接続台数ポーリング（2秒ごとに変化を検知して Notify） ─────────────────────
async def _poll_connections() -> None:
    last_count = -1
    while True:
        await asyncio.sleep(2)
        if server is None:
            continue
        count = await _get_le_connection_count()
        if count != last_count:
            last_count = count
            _notify_count(count)


# ─── 接続台数を全クライアントへ Notify ──────────────────────────────────────────
def _notify_count(count: int) -> None:
    """受け取った接続台数を META Characteristic で Notify し、_notified_count を更新する。"""
    global _notified_count
    if server is None:
        return
    _notified_count = count
    logger.info("[META] 接続台数通知: %d 台", count)
    char = server.get_characteristic(META_CHAR_UUID)
    if char is None:
        return
    char.value = bytearray([count & 0xFF])
    server.update_value(SERVICE_UUID, META_CHAR_UUID)


# ─── BlessServer の接続/切断コールバック ─────────────────────────────────────
def on_connect(client_address: str, _server: Any) -> None:
    connected_devices.add(client_address)
    count = len(connected_devices)
    logger.info("[CONNECT] %s (合計 %d 台)", client_address, count)
    _notify_count(count)


def on_disconnect(client_address: str, _server: Any) -> None:
    connected_devices.discard(client_address)
    count = len(connected_devices)
    logger.info("[DISCONNECT] %s (残 %d 台)", client_address, count)
    _notify_count(count)


# ─── Characteristic 読み取りリクエスト ────────────────────────────────────────
def read_request(characteristic: Any, **kwargs: Any) -> bytearray:
    uuid = str(characteristic.uuid).lower()

    if uuid == META_CHAR_UUID.lower():
        return bytearray([_notified_count & 0xFF])

    if uuid == RX_CHAR_UUID.lower():
        return characteristic.value or bytearray()

    return bytearray()


# ─── Characteristic 書き込みリクエスト（Android → ラズパイ） ─────────────────
def write_request(characteristic: Any, value: Any, **kwargs: Any) -> None:
    uuid = str(characteristic.uuid).lower()

    if uuid != TX_CHAR_UUID.lower():
        return

    raw: bytes = bytes(value) if not isinstance(value, (bytes, bytearray)) else bytes(value)

    # メッシュのスレッドのゲートウェイに渡す（フレームの組み立て・送信・配送状態）
    if _gateway is not None:
        _mesh_node.post(lambda: _gateway.on_ble_write(raw))


# ─── メッシュ（mesh/）──────────────────────────────────────────────────────────────
def _mesh_on_deliver(d) -> None:
    """メッシュのスレッドで呼ばれる。"""
    text = d.payload.decode("utf-8", errors="replace")
    logger.info("[MESH RX] 0x%04X（%s ホップ）: %s", d.src, d.hops, text[:80])
    if _gateway is not None:
        _gateway.on_deliver(d)


def _ble_notify_from_mesh(chunk: bytes) -> None:
    """メッシュのスレッドから呼ばれる。書き出しはイベントループの _ble_notifier が行う。"""
    if _loop is not None and _ble_out is not None:
        _loop.call_soon_threadsafe(_ble_out.put_nowait, chunk)


async def _ble_notifier() -> None:
    """スマホへの通知を 1 チャンクずつ、間をあけて書き出す。"""
    while True:
        chunk = await _ble_out.get()
        if server is not None:
            rx_char = server.get_characteristic(RX_CHAR_UUID)
            if rx_char is not None:
                rx_char.value = bytearray(chunk)
                server.update_value(SERVICE_UUID, RX_CHAR_UUID)
        await asyncio.sleep(_BLE_NOTIFY_GAP_SEC)


def _mesh_on_event(event: str, info: dict) -> None:
    """メッシュのスレッドで呼ばれる。ログに出し、ゲートウェイ（配送状態）に渡す。"""
    if _gateway is not None:
        _gateway.on_event(event, info)
    if event == "delivered":
        logger.info("[MESH] 届いた → 0x%04X msg_id=%08X（%d ホップ, %d 回目）",
                    info["dest"], info["msg_id"], info["hops"], info["attempts"])
    elif event == "send_failed":
        logger.warning("[MESH] 届かず → 0x%04X msg_id=%08X", info["dest"], info["msg_id"])
    elif event == "key_conflict":
        logger.warning("[MESH] 0x%04X が登録済みと違う鍵で名乗っています（指紋 %s）。"
                       "ノードを入れ替えたなら python3 -m mesh.nodedb <nodedb.json> forget %d",
                       info["addr"], info["fingerprint"], info["addr"])
    elif event == "peer":
        logger.info("[MESH] ピア 0x%04X %s %s（指紋 %s）", info["addr"], info["role"],
                    info["name"], info["fingerprint"])
    elif event not in ("key_wait", "key_ready", "broadcast_relayed"):
        logger.info("[MESH] %s %s", event, info)


def _lora_info(cp) -> dict:
    """INFO で知らせる LoRa の設定（setting.ini の値。距離テストの記録に残すため）。"""
    section = lora_e220_b.CONFIG_SECTION
    info = {}
    for key, ini in (("sf", "sf"), ("bw", "bw"), ("power", "transmitting_power"), ("ch", "own_channel")):
        try:
            info[key] = int(float(cp.get(section, ini)))
        except (ValueError, KeyError, configparser.Error):
            pass
    return info


def _start_mesh() -> threading.Thread:
    global _mesh_node, _gateway, _ble_out
    import os as _os
    from mesh.config import apply_overrides, load_mesh_config, make_router_factory, save_hop_override
    from mesh.explog import ExpLog, LoggingStore
    from mesh.e220config import E220Config, make_gpio
    from mesh.gateway import MeshGateway
    from mesh.gnss import GnssReader, GnssState, load_gnss_settings
    from mesh.rangetest import RangePort, RangeTester
    from mesh.realtime import E220Port, RealtimeNode
    from mesh.store import Store

    cp = lora_e220_b.load_config_parser()
    mc = load_mesh_config(cp, lora_e220_b.CONFIG_PATH)
    mc.address = lora_e220_b.SELF_ADDRESS          # --self-address を反映
    ini_hop = apply_overrides(mc)                  # アプリから変えた hop_limit（state/overrides.json）を優先
    # 実験用のログ（環境変数 ADREN_EXPLOG_DIR があるときだけ。なければ今までと同じ）
    explog = ExpLog.for_config(mc, lora_e220_b.CONFIG_PATH, "bridge")
    on_event = explog.wrap_event(_mesh_on_event) if explog else _mesh_on_event
    factory, identity, _ = make_router_factory(mc, on_event=on_event)
    # 距離テスト（mesh/rangetest.py）のパケットだけ、メッシュに渡さず抜き出す
    def _on_air(sf: int, bw_hz: int) -> None:       # 距離テストで SF・帯域幅を変えたら、送信時間の計算もそろえる
        _mesh_node.router.sf = sf
        _mesh_node.router.bw_hz = bw_hz
    range_tester = RangeTester(mc.address, sf=mc.sf, bw_hz=mc.bw_hz, airtime_budget=mc.airtime_budget,
                               config=E220Config(lora_e220_b._get_serial, make_gpio(), lora_e220_b.flush_rx),
                               on_air=_on_air)
    _mesh_node = RealtimeNode(RangePort(E220Port(), range_tester), factory, address=mc.address,
                              on_deliver=_mesh_on_deliver, explog=explog)
    _ble_out = asyncio.Queue()
    store_path = _os.path.join(mc.state_dir, "store.db")
    store = LoggingStore(explog, store_path) if explog else Store(store_path)
    if explog:
        explog.attach(_mesh_node)
        logger.info("[EXPLOG] 実験用ログ: %s", explog.path)
    # ノードの GNSS（L76K）。setting.ini の [GNSS] port があるときだけ（mesh/gnss.py）
    gnss = None
    gnss_cfg = load_gnss_settings(cp)
    if gnss_cfg:
        gnss = GnssReader(gnss_cfg[0], gnss_cfg[1],
                          GnssState(_os.path.join(mc.state_dir, "gnss_install.json")))
        gnss.start()
        logger.info("[INIT] GNSS: %s（%d bps）", gnss_cfg[0], gnss_cfg[1])
    _gateway = MeshGateway(
        _mesh_node, _mesh_node.router, store, _ble_notify_from_mesh,
        info={"name": mc.node_name, "routing": mc.routing, "hop_limit": mc.hop_limit,
              "group": mc.group_key is not None, "fingerprint": identity.fingerprint,
              "lora": _lora_info(cp)},
        default_dest=lora_e220_b.TARGET_ADDRESS, range_tester=range_tester,
        hop_default=ini_hop, save_hop=lambda v: save_hop_override(mc.state_dir, v), gnss=gnss,
        msg_dedup=mc.msg_dedup, resend_on_recovery=mc.resend_on_recovery)
    _mesh_node.post(_gateway.start)
    logger.info("[INIT] v2 メッシュ  self=0x%04X  役割=%s  経路=%s  hop_limit=%d%s  指紋=%s  グループ鍵=%s",
                mc.address, mc.role, mc.routing, mc.hop_limit,
                "" if mc.hop_limit == ini_hop else "（アプリで変更。setting.ini は {}）".format(ini_hop),
                identity.fingerprint, "あり" if mc.group_key else "なし")
    logger.info("[INIT] 重複の排除（msg_dedup）=%s  回復で送り直し（resend_on_recovery）=%s  "
                "電波の仮の上限 %.0f 秒/時（%s）",
                "on" if mc.msg_dedup else "off", "on" if mc.resend_on_recovery else "off",
                mc.airtime_budget, mc.airtime_cap_mode)
    if mc.group_key is None:
        logger.warning("[INIT] group_key_hex が未設定のため、ブロードキャスト（チャット・災害投稿）を送れません")
    thread = threading.Thread(
        target=_mesh_node.run_forever, args=(_mesh_stop,),
        kwargs={"on_error": lambda e: logger.exception("[MESH] ループでエラー: %s", e)},
        name="mesh", daemon=True)
    thread.start()
    return thread


# ─── メイン ────────────────────────────────────────────────────────────────────
async def main() -> None:
    global server, _loop

    _loop = asyncio.get_running_loop()
    logger.info("LPWA アドレス: SELF=0x%04X  TARGET=0x%04X  CH=0x%02X",
                lora_e220_b.SELF_ADDRESS, lora_e220_b.TARGET_ADDRESS, lora_e220_b.TARGET_CHANNEL)

    mesh_thread = _start_mesh()

    ble_name = _ble_name()
    server = BlessServer(name=ble_name)
    server.read_request_func = read_request
    server.write_request_func = write_request

    # bless >= 0.2.7 では on_connect / on_disconnect をサポート
    if hasattr(server, "on_connect"):
        server.on_connect = on_connect      # type: ignore[assignment]
    if hasattr(server, "on_disconnect"):
        server.on_disconnect = on_disconnect  # type: ignore[assignment]

    # ── サービス追加 ────────────────────────────────────────────────────────────
    await server.add_new_service(SERVICE_UUID)

    # TX: Android → ラズパイ（Write / WriteWithoutResponse）
    await server.add_new_characteristic(
        SERVICE_UUID,
        TX_CHAR_UUID,
        BlessGATTCharacteristicProperties.write
        | BlessGATTCharacteristicProperties.write_without_response,
        None,
        BlessGATTCharacteristicPermissions.writeable,
    )

    # RX: ラズパイ → Android（Notify）
    await server.add_new_characteristic(
        SERVICE_UUID,
        RX_CHAR_UUID,
        BlessGATTCharacteristicProperties.notify
        | BlessGATTCharacteristicProperties.read,
        bytearray(b""),
        BlessGATTCharacteristicPermissions.readable,
    )

    # META: 接続台数通知（Notify + Read）
    await server.add_new_characteristic(
        SERVICE_UUID,
        META_CHAR_UUID,
        BlessGATTCharacteristicProperties.notify
        | BlessGATTCharacteristicProperties.read,
        bytearray([0]),
        BlessGATTCharacteristicPermissions.readable,
    )

    # ── 広告開始 ────────────────────────────────────────────────────────────────
    try:
        await server.start()
    except Exception as e:
        logger.error("[BLE] BLE サーバーを起動できません: %s", e)
        logger.error("      Bluetooth の状態を確認してください: systemctl is-active bluetooth / "
                     "bluetoothctl show（Powered: yes）/ rfkill list bluetooth。"
                     "広告の登録に失敗し続けるときは sudo bash ble_reset.sh")
        if mesh_thread is not None:
            _mesh_stop.set()
            await asyncio.get_running_loop().run_in_executor(None, mesh_thread.join, 2)
        raise SystemExit(1)
    await asyncio.sleep(1)
    logger.info("BLEサーバー起動: name=%s  service=%s", ble_name, SERVICE_UUID)
    logger.info("Android からの接続待機中... (Ctrl+C で停止)")

    poll_task = asyncio.create_task(_poll_connections())

    tasks = [poll_task, asyncio.create_task(_ble_notifier())]
    logger.info("LPWA統合モード (v2 メッシュ) で起動")

    try:
        stop_event = asyncio.Event()
        await stop_event.wait()
    except (KeyboardInterrupt, asyncio.CancelledError):
        pass
    finally:
        for t in tasks:
            t.cancel()
            try:
                await t
            except asyncio.CancelledError:
                pass
        if mesh_thread is not None:
            _mesh_stop.set()
            await asyncio.get_running_loop().run_in_executor(None, mesh_thread.join, 2)
        await server.stop()
        logger.info("BLEサーバー停止")


if __name__ == "__main__":
    _parser = argparse.ArgumentParser(description="ADREN BLE-LPWA ブリッジサーバー")
    _parser.add_argument(
        "--target-address",
        type=lambda x: int(x, 0),
        metavar="ADDR",
        help="LPWA 送信先アドレス（例: 0x0001, 1）。省略時は setting.ini の値を使用",
    )
    _parser.add_argument(
        "--self-address",
        type=lambda x: int(x, 0),
        metavar="ADDR",
        help="自ノードアドレス（例: 0x0002, 2）。省略時は setting.ini の値を使用",
    )
    # 旧方式（v1）のオプション。古い起動コマンドで渡されても止まらないように受け付けて無視する
    for _opt in ("--ttl", "--peer"):
        _parser.add_argument(_opt, action="append", help=argparse.SUPPRESS)
    _parser.add_argument("--crypto", action="store_true", help=argparse.SUPPRESS)
    _parser.add_argument("--legacy", action="store_true", help=argparse.SUPPRESS)
    _args = _parser.parse_args()
    if _args.legacy:
        _parser.error("--legacy（v1）は削除しました。全ノードを v2 で動かしてください")
    if _args.ttl or _args.crypto or _args.peer:
        logger.warning("--ttl / --crypto / --peer は旧方式（v1）のオプションのため無視します。"
                       "v2 は setting.ini の hop_limit を使い、常に暗号化します")

    if _args.target_address is not None:
        lora_e220_b.TARGET_ADDRESS = _args.target_address
    if _args.self_address is not None:
        lora_e220_b.SELF_ADDRESS = _args.self_address

    if sys.platform.startswith("win"):
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
