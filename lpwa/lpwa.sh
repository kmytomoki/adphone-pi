#!/bin/bash
# =============================================================
#  lpwa.sh  ―  LPWA 通信ワンコマンドラッパー
#
#  使い方:
#    chmod +x lpwa.sh                              # 初回のみ
#    ./lpwa.sh doctor                              # この Pi を調べる（何も変えない）
#    ./lpwa.sh setup 7                             # pi7 として、足りないところだけ直す
#    ./lpwa.sh status                              # 現在の setting.ini の設定を表示
#    ./lpwa.sh config --own 1                      # アドレスを設定して E220 に書き込む
#    ./lpwa.sh bridge                              # BLE-LPWA ブリッジ起動（v2 メッシュ）
#    ./lpwa.sh bridge --own 2 --target 1           # アドレスを上書きしてブリッジ起動
#    ./lpwa.sh mesh                                # v2 メッシュノード起動（mesh_node.py）
#    ./lpwa.sh mesh --own 2                        # アドレスを上書きして起動
#
#  v2（既定）: 管理型フラッディング・常に暗号化・鍵は state/ に保存（ROUTING_PLAN.md Phase 3）
#    setting.ini: hop_limit / role（CLIENT・ROUTER・CLIENT_MUTE）/ node_name / group_key_hex
#    mesh 対話コマンド: <宛先> <本文> / all <本文> / nodes / forget <addr> / announce / stats
#
#  グループ鍵設定 (setting.ini):
#    group_key_hex = <64桁hex>                      # 32バイト AES-256 グループ鍵
#    group_key_id  = 0                              # 鍵ローテーション識別子 (0〜255)
#    packet_gap_sec = 0.2                            # 受信フレーム終端判定ギャップ(秒)
#    transport_frame_enabled = 1                     # magic/len/crc 外層フレーム有効化
#    transport_legacy_fallback = 0                   # フレーム不一致時に生ペイロード許容
#    ./lpwa.sh service install                     # 自動起動サービスを登録（電源 ON で起動）
#    ./lpwa.sh service status                      # サービスの状態確認
#    ./lpwa.sh service log                         # リアルタイムログ表示
#    ./lpwa.sh test                                # テスト（tests/）を実行
#    ./lpwa.sh receive                             # 生受信モード（デバッグ用）
#    ./lpwa.sh send                                # 生送信モード（デバッグ用）
#
#  オプション:
#    --own    ADDR   自ノードアドレス（0〜65534, 例: 1）
#    --target ADDR   送信先アドレス（0〜65535, 65535=ブロードキャスト）
#    --port   PATH   シリアルポート（デフォルト: /dev/ttyS0）
# =============================================================

set -e

# ── スクリプトのあるディレクトリを自動検出 ───────────────────
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CONFIG_DIR="$SCRIPT_DIR/config_code"
OP_DIR="$SCRIPT_DIR/operation_code"
SETTING_INI="$CONFIG_DIR/setting.ini"

# ── E220 の動作モード（M0 = GPIO5, M1 = GPIO6） ────────────────
# 通常モード = M0/M1 とも Low、設定モード = 両方 High。
# GPIO6 は起動直後にプルアップで High なので、送受信の前に必ず通常モードにする。
# Raspberry Pi OS（Bookworm 以降）の pinctrl を使う。ない古い OS では wiringpi 版の mode0.py / mode3.py。
e220_mode() {   # $1 = normal | config
    local level=dl script=mode0.py
    if [[ "$1" == "config" ]]; then level=dh; script=mode3.py; fi
    if command -v pinctrl >/dev/null 2>&1; then
        pinctrl set 5 op "$level" && pinctrl set 6 op "$level" || return 1
    else
        python3 "$CONFIG_DIR/$script" || return 1
    fi
    sleep 0.5   # E220 がモードを切り替え終わるのを待つ
}

# ── ブリッジ本体の場所 ─────────────────────────────────────
# リポジトリ構成: Raspberry/ble_final_version/、Pi 上の配置: ~/work/ble/（このスクリプトは ~/work/lpwa/sample_code/）
find_bridge_dir() {
    local d
    for d in "$SCRIPT_DIR/../ble_final_version" "$SCRIPT_DIR/../../ble"; do
        if [[ -f "$d/adphone_ble_lpwa_bridge.py" ]]; then
            (cd "$d" && pwd)
            return 0
        fi
    done
    return 1
}

# ── デフォルト設定 ──────────────────────────────────────────
PORT="/dev/ttyS0"
OWN_ADDRESS=""
TARGET_ADDRESS_ARG=""

# ── 色付きログ ───────────────────────────────────────────────
GREEN='\033[0;32m'; YELLOW='\033[1;33m'
RED='\033[0;31m';   CYAN='\033[0;36m'; NC='\033[0m'

info()    { echo -e "${CYAN}[INFO]${NC}  $1"; }
success() { echo -e "${GREEN}[OK]${NC}    $1"; }
warn()    { echo -e "${YELLOW}[WARN]${NC}  $1"; }
error()   { echo -e "${RED}[ERROR]${NC} $1"; exit 1; }

# ── setting.ini から値を読む ─────────────────────────────────
ini_get() {
    python3 -c "
import configparser, sys
cfg = configparser.ConfigParser()
cfg.read('$SETTING_INI')
print(cfg.get('E220-900JP', sys.argv[1], fallback=sys.argv[2]))
" "$1" "$2"
}

# ── setting.ini の値を更新する ───────────────────────────────
ini_set() {
    python3 -c "
import configparser, sys
cfg = configparser.ConfigParser()
cfg.read('$SETTING_INI')
cfg.set('E220-900JP', sys.argv[1], sys.argv[2])
with open('$SETTING_INI', 'w') as f:
    cfg.write(f)
" "$1" "$2"
}

# ── 診断とセットアップ（tools/node_setup.py。root が要る） ───────
case "${1:-}" in
    doctor|setup)
        exec sudo python3 -B "$SCRIPT_DIR/tools/node_setup.py" "$@" ;;
esac

# ── 引数パース ───────────────────────────────────────────────
SUBCOMMAND=""
SERVICE_ACTION="status"  # service サブコマンドのアクション（デフォルト: status）
while [[ $# -gt 0 ]]; do
    case "$1" in
        config|receive|send|status|bridge|mesh|test|service)
            SUBCOMMAND="$1"; shift ;;
        install|start|stop|restart|enable|disable|log|uninstall)
            SERVICE_ACTION="$1"; shift ;;
        --own)
            OWN_ADDRESS="$2"; shift 2 ;;
        --target)
            TARGET_ADDRESS_ARG="$2"; shift 2 ;;
        --port)
            PORT="$2"; shift 2 ;;
        -h|--help)
            sed -n '2,20p' "$0" | sed 's/^#  *//'
            exit 0 ;;
        *)
            error "不明な引数: $1\n使い方: $0 {doctor|setup|status|config|bridge|service|test|receive|send} [オプション]" ;;
    esac
done

[[ -z "$SUBCOMMAND" ]] && {
    echo "使い方: $0 {doctor|setup|status|config|bridge|service|test|receive|send} [--own ADDR] [--target ADDR] [--port PATH]"
    exit 1
}

# ── サブコマンド実行 ─────────────────────────────────────────
case "$SUBCOMMAND" in

    status)
        echo -e "\n${CYAN}=== 現在のアドレス設定 (setting.ini) ===${NC}"
        OWN=$(ini_get own_address 0)
        TGT=$(ini_get target_address 65535)
        HOP=$(ini_get hop_limit 3)
        printf "  %-20s %d  (0x%04X)\n" "自ノードアドレス:"  "$OWN" "$OWN"
        if [[ "$TGT" -eq 65535 ]]; then
            printf "  %-20s %d  (0xFFFF = ブロードキャスト)\n" "送信先アドレス:" "$TGT"
        else
            printf "  %-20s %d  (0x%04X)\n" "送信先アドレス:" "$TGT" "$TGT"
        fi
        printf "  %-20s %d\n" "hop_limit:" "$HOP"

        GK=$(ini_get group_key_hex "")
        GK_ID=$(ini_get group_key_id 0)
        if [[ -n "$GK" ]]; then
            GK_HEAD="${GK:0:8}"
            GK_TAIL="${GK: -8}"
            printf "  %-20s key_id=%s  (%s...%s)\n" "グループ鍵:" "$GK_ID" "$GK_HEAD" "$GK_TAIL"
        else
            printf "  %-20s 未設定\n" "グループ鍵:"
        fi
        GAP=$(ini_get packet_gap_sec 0.2)
        FRAME_ON=$(ini_get transport_frame_enabled 1)
        FRAME_FALLBACK=$(ini_get transport_legacy_fallback 0)
        printf "  %-20s %s sec\n" "packet_gap_sec:" "$GAP"
        printf "  %-20s %s\n" "frame_enabled:" "$FRAME_ON"
        printf "  %-20s %s\n" "legacy_fallback:" "$FRAME_FALLBACK"
        echo ""
        ;;

    config)
        echo -e "\n${CYAN}=== モード設定 & Apply ===${NC}"

        # アドレスが指定されていれば setting.ini を更新
        if [[ -n "$OWN_ADDRESS" ]]; then
            info "自ノードアドレスを $OWN_ADDRESS に設定..."
            ini_set own_address "$OWN_ADDRESS"
            success "own_address = $OWN_ADDRESS"
        fi
        if [[ -n "$TARGET_ADDRESS_ARG" ]]; then
            info "送信先アドレスを $TARGET_ADDRESS_ARG に設定..."
            ini_set target_address "$TARGET_ADDRESS_ARG"
            success "target_address = $TARGET_ADDRESS_ARG"
        fi

        # 現在の設定を表示
        OWN=$(ini_get own_address 0)
        TGT=$(ini_get target_address 65535)
        info "適用する設定: 自ノード=0x$(printf '%04X' $OWN)  送信先=0x$(printf '%04X' $TGT)"

        cd "$CONFIG_DIR" || error "config_code/ が見つかりません: $CONFIG_DIR"

        info "E220 を設定モードに切り替え中 (M0/M1 = High)..."
        e220_mode config || error "設定モードに切り替えられません（pinctrl / mode3.py）"

        info "config_cui.py --apply を実行中 ($PORT)..."
        if ! python3 config_cui.py "$PORT" --apply; then
            e220_mode normal
            error "config_cui.py の実行に失敗しました（E220 は通常モードに戻しました）"
        fi
        success "設定 Apply 完了"
        info "書き込んだ設定:"
        python3 config_cui.py "$PORT" --list | sed -n '/現在の設定一覧/,$p' || true

        e220_mode normal || error "通常モードに戻せません。M0/M1（GPIO5/6）を確認してください"
        success "E220 を通常モードに戻しました"
        ;;

    receive)
        echo -e "\n${CYAN}=== 受信モード ===${NC}"
        OWN=$(ini_get own_address 0)
        info "自ノードアドレス: 0x$(printf '%04X' $OWN)"

        cd "$OP_DIR" || error "operation_code/ が見つかりません: $OP_DIR"

        e220_mode normal || error "E220 を通常モードに切り替えられません（pinctrl / mode0.py）"

        info "receive.py を起動中 ($PORT --rssi)..."
        python3 receive.py "$PORT" --rssi
        ;;

    send)
        echo -e "\n${CYAN}=== 送信モード ===${NC}"

        # CLI 引数 > setting.ini の順で送信先アドレスを決定
        if [[ -n "$TARGET_ADDRESS_ARG" ]]; then
            SEND_TARGET="$TARGET_ADDRESS_ARG"
        else
            SEND_TARGET=$(ini_get target_address 65535)
        fi
        info "送信先アドレス: 0x$(printf '%04X' $SEND_TARGET)"

        cd "$OP_DIR" || error "operation_code/ が見つかりません: $OP_DIR"

        e220_mode normal || error "E220 を通常モードに切り替えられません（pinctrl / mode0.py）"

        info "send.py を起動中 ($PORT, target=$SEND_TARGET)..."
        python3 send.py "$PORT" -f --target_address "$SEND_TARGET" --target_channel 0 < ascii_data.txt
        ;;

    bridge)
        echo -e "\n${CYAN}=== BLE-LPWA アドホックブリッジ ===${NC}"
        if systemctl is-active --quiet adphone-bridge 2>/dev/null; then
            error "自動起動のサービス（adphone-bridge）が動いています。BLE とシリアルを取り合うので、先に $0 service stop で止めてください"
        fi
        BRIDGE_DIR="$(find_bridge_dir)" || error "ブリッジスクリプトが見つかりません（../ble_final_version または ../../ble）"
        BRIDGE="$BRIDGE_DIR/adphone_ble_lpwa_bridge.py"

        # 仮想環境の python3 を優先使用（bless 等が venv にインストールされているため）
        VENV_PY="$BRIDGE_DIR/.venv/bin/python3"
        if [[ -x "$VENV_PY" ]]; then
            PY="$VENV_PY"
            info "Python: $PY (venv)"
        else
            PY="python3"
            warn ".venv が見つかりません。システム python3 を使用します: $BRIDGE_DIR/.venv"
        fi

        OWN=$(ini_get own_address 0)
        TGT=$(ini_get target_address 65535)
        info "自ノード: 0x$(printf '%04X' $OWN)  送信先: 0x$(printf '%04X' $TGT)"

        # E220 を通常モードに切り替え
        info "E220 を通常モードに切り替え中 (M0/M1 = Low)..."
        e220_mode normal 2>/dev/null || \
            warn "E220 を通常モードにできませんでした。/boot/firmware/config.txt の gpio=5,6=op,dl を確認してください"

        # setting.ini の値を読み、CLI 引数で上書き（常にブリッジスクリプトへ渡す）
        EFF_OWN="${OWN_ADDRESS:-$(ini_get own_address 0)}"
        EFF_TGT="${TARGET_ADDRESS_ARG:-$(ini_get target_address 65535)}"
        BRIDGE_ARGS="--self-address $EFF_OWN --target-address $EFF_TGT"

        info "ブリッジ起動中... (Ctrl+C で停止)"
        sudo "$PY" -B "$BRIDGE" $BRIDGE_ARGS
        ;;

    mesh)
        echo -e "\n${CYAN}=== メッシュノード ===${NC}"
        MESH="$SCRIPT_DIR/mesh_node.py"
        [[ -f "$MESH" ]] || error "メッシュノードが見つかりません: $MESH"

        # venv の python3 を優先使用（cryptography 等が venv に入っているため）
        VENV_PY="$SCRIPT_DIR/.venv/bin/python3"
        if [[ -x "$VENV_PY" ]]; then
            PY="$VENV_PY"
            info "Python: $PY (venv)"
        else
            PY="python3"
            warn ".venv が見つかりません。システム python3 を使用します: $SCRIPT_DIR/.venv"
        fi

        # アドレスを setting.ini から読み、CLI 引数で上書き
        if [[ -n "$OWN_ADDRESS" ]]; then
            info "自ノードアドレスを $OWN_ADDRESS に設定..."
            ini_set own_address "$OWN_ADDRESS"
            success "own_address = $OWN_ADDRESS"
        fi

        OWN=$(ini_get own_address 0)
        info "自ノード: 0x$(printf '%04X' $OWN)  hop_limit=$(ini_get hop_limit 3)"

        # E220 を通常モードに切り替え
        info "E220 を通常モードに切り替え中 (M0/M1 = Low)..."
        e220_mode normal 2>/dev/null || \
            warn "E220 を通常モードにできませんでした。/boot/firmware/config.txt の gpio=5,6=op,dl を確認してください"

        info "メッシュノード起動中... (Ctrl+C で停止)"
        # 鍵ファイル（state/、パーミッション 600）をブリッジと共有するため root で動かす
        sudo "$PY" -B "$MESH"
        ;;

    test)
        echo -e "\n${CYAN}=== テスト (tests/) ===${NC}"
        (cd "$SCRIPT_DIR" && python3 -m unittest discover -s tests) || error "tests/ に失敗あり"
        ;;

    service)
        ACTION="$SERVICE_ACTION"
        SVC="adphone-bridge"
        SVC_FILE="/etc/systemd/system/$SVC.service"
        BRIDGE_DIR="$(find_bridge_dir || echo "")"
        BRIDGE="$BRIDGE_DIR/adphone_ble_lpwa_bridge.py"
        VENV_PY="$BRIDGE_DIR/.venv/bin/python3"
        [[ -x "$VENV_PY" ]] || VENV_PY="python3"

        case "$ACTION" in
            install)
                [[ -f "$BRIDGE" ]] || error "ブリッジスクリプトが見つかりません: $BRIDGE"
                info "サービスファイルを生成中..."
                info "  Python  : $VENV_PY"
                info "  Bridge  : $BRIDGE"
                sudo tee "$SVC_FILE" > /dev/null << EOF
[Unit]
Description=ADREN BLE-LPWA bridge (v2 mesh)
After=bluetooth.service
Wants=bluetooth.service
# BLE やシリアルの準備が遅れて起動に失敗しても、何度でも再試行する
StartLimitIntervalSec=0

[Service]
Type=simple
User=root
WorkingDirectory=$SCRIPT_DIR
# ログをすぐ journal に出す（print の出力をためない）
Environment=PYTHONUNBUFFERED=1
# Bluetooth がソフトウェアでブロックされていると BLE の広告を登録できない（先頭の - は失敗しても続ける）
ExecStartPre=-/usr/sbin/rfkill unblock bluetooth
# E220 を通常モードにする（M0 = GPIO5, M1 = GPIO6 を Low）。GPIO6 は起動直後にプルアップで High のため
ExecStartPre=-/usr/bin/pinctrl set 5 op dl
ExecStartPre=-/usr/bin/pinctrl set 6 op dl
ExecStart=$VENV_PY -B $BRIDGE
Restart=on-failure
RestartSec=10
# Ctrl+C と同じ SIGINT で止め、BLE サーバーとメッシュのスレッドを片付けさせる
KillSignal=SIGINT
TimeoutStopSec=15
StandardOutput=journal
StandardError=journal

[Install]
WantedBy=multi-user.target
EOF
                sudo systemctl daemon-reload
                sudo systemctl enable "$SVC"
                sudo systemctl start  "$SVC"
                success "サービス登録完了 → 電源 ON で自動起動します"
                info "ログ: $0 service log / 状態: $0 service status"
                info "手動で ./lpwa.sh bridge を動かすときは、先に $0 service stop で止めること（BLE とシリアルを取り合うため）"
                echo ""
                sudo systemctl status "$SVC" --no-pager
                ;;
            start)     sudo systemctl start   "$SVC" && success "起動しました" ;;
            stop)      sudo systemctl stop    "$SVC" && success "停止しました" ;;
            restart)   sudo systemctl restart "$SVC" && success "再起動しました" ;;
            enable)    sudo systemctl enable  "$SVC" && success "自動起動を有効化しました" ;;
            disable)   sudo systemctl disable "$SVC" && success "自動起動を無効化しました" ;;
            status)    sudo systemctl status  "$SVC" --no-pager ;;
            log)       sudo journalctl -u "$SVC" -f ;;
            uninstall)
                sudo systemctl stop    "$SVC" 2>/dev/null || true
                sudo systemctl disable "$SVC" 2>/dev/null || true
                sudo rm -f "$SVC_FILE"
                sudo systemctl daemon-reload
                success "サービスを削除しました"
                ;;
            *)
                error "不明なアクション: $ACTION\n使い方: $0 service {install|start|stop|restart|enable|disable|status|log|uninstall}"
                ;;
        esac
        ;;
esac

success "完了: $SUBCOMMAND"
