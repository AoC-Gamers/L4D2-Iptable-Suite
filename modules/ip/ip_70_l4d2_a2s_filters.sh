#!/bin/bash

ip_70_l4d2_a2s_filters_metadata() {
    cat << 'EOF'
ID=ip_l4d2_a2s_filters
ALIASES=l4d2_a2s_filters
DESCRIPTION=Applies A2S/Steam Group filters and short-flood controls for GameServer
REQUIRED_VARS=TYPECHAIN L4D2_GAMESERVER_UDP_PORTS L4D2_SOURCETV_UDP_PORTS LOG_PREFIX_A2S_INFO LOG_PREFIX_A2S_PLAYERS LOG_PREFIX_A2S_RULES LOG_PREFIX_STEAM_GROUP LOG_PREFIX_L4D2_CONNECT LOG_PREFIX_L4D2_RESERVE
OPTIONAL_VARS=A2S_INFO_RATE A2S_INFO_BURST A2S_PLAYERS_RATE A2S_PLAYERS_BURST A2S_RULES_RATE A2S_RULES_BURST STEAM_GROUP_RATE STEAM_GROUP_BURST L4D2_LOGIN_RATE L4D2_LOGIN_BURST L4D2_OOB_GLOBAL_RATE L4D2_OOB_GLOBAL_BURST SOURCETV_OOB_GLOBAL_RATE SOURCETV_OOB_GLOBAL_BURST ENABLE_STEAM_GROUP_FILTER STEAM_GROUP_SIGNATURES
DEFAULTS=TYPECHAIN=0 L4D2_GAMESERVER_UDP_PORTS=27015 L4D2_SOURCETV_UDP_PORTS=27020 A2S_INFO_RATE=16 A2S_INFO_BURST=80 A2S_PLAYERS_RATE=12 A2S_PLAYERS_BURST=60 A2S_RULES_RATE=8 A2S_RULES_BURST=40 STEAM_GROUP_RATE=6 STEAM_GROUP_BURST=30 L4D2_LOGIN_RATE=4 L4D2_LOGIN_BURST=16 L4D2_OOB_GLOBAL_RATE=240 L4D2_OOB_GLOBAL_BURST=960 SOURCETV_OOB_GLOBAL_RATE=240 SOURCETV_OOB_GLOBAL_BURST=960 ENABLE_STEAM_GROUP_FILTER=true STEAM_GROUP_SIGNATURES=69 LOG_PREFIX_A2S_INFO=A2S_INFO_FLOOD: LOG_PREFIX_A2S_PLAYERS=A2S_PLAYERS_FLOOD: LOG_PREFIX_A2S_RULES=A2S_RULES_FLOOD: LOG_PREFIX_STEAM_GROUP=STEAM_GROUP_FLOOD: LOG_PREFIX_L4D2_CONNECT=L4D2_CONNECT_FLOOD: LOG_PREFIX_L4D2_RESERVE=L4D2_RESERVE_FLOOD:
EOF
}

ip_70_l4d2_a2s_filters_validate_non_negative_int() {
    local key="$1"
    local value="$2"

    if ! [[ "$value" =~ ^[0-9]+$ ]]; then
        echo "ERROR: ip_l4d2_a2s_filters: $key must be numeric"
        return 2
    fi

    if [ "$value" -lt 0 ]; then
        echo "ERROR: ip_l4d2_a2s_filters: $key must be >= 0"
        return 2
    fi
}

ip_70_l4d2_a2s_filters_limit_disabled() {
    local rate="$1"
    local burst="$2"

    [ "$rate" -eq 0 ] || [ "$burst" -eq 0 ]
}

ip_70_l4d2_a2s_filters_validate_bool() {
    local key="$1"
    local value="$2"

    case "$value" in
        true|false) ;;
        *)
            echo "ERROR: ip_l4d2_a2s_filters: $key must be true or false"
            return 2
            ;;
    esac
}

ip_70_l4d2_a2s_filters_validate() {
    case "${TYPECHAIN:-}" in
        0|1|2) ;;
        *)
            echo "ERROR: ip_l4d2_a2s_filters: TYPECHAIN must be 0, 1 or 2"
            return 2
            ;;
    esac

    local key
    for key in \
        A2S_INFO_RATE A2S_INFO_BURST \
        A2S_PLAYERS_RATE A2S_PLAYERS_BURST \
        A2S_RULES_RATE A2S_RULES_BURST \
        STEAM_GROUP_RATE STEAM_GROUP_BURST \
        L4D2_LOGIN_RATE L4D2_LOGIN_BURST; do
        ip_70_l4d2_a2s_filters_validate_non_negative_int "$key" "${!key:-}" || return $?
    done

    for key in L4D2_OOB_GLOBAL_RATE L4D2_OOB_GLOBAL_BURST SOURCETV_OOB_GLOBAL_RATE SOURCETV_OOB_GLOBAL_BURST; do
        if ! [[ "${!key:-}" =~ ^[1-9][0-9]*$ ]]; then
            echo "ERROR: ip_l4d2_a2s_filters: $key must be a positive integer"
            return 2
        fi
    done

    ip_70_l4d2_a2s_filters_validate_bool ENABLE_STEAM_GROUP_FILTER "${ENABLE_STEAM_GROUP_FILTER:-}" || return $?

    local steam_signatures="${STEAM_GROUP_SIGNATURES//[[:space:]]/}"
    if [ "${ENABLE_STEAM_GROUP_FILTER}" = "true" ]; then
        if [ -z "$steam_signatures" ]; then
            echo "ERROR: ip_l4d2_a2s_filters: STEAM_GROUP_SIGNATURES cannot be empty when ENABLE_STEAM_GROUP_FILTER=true"
            return 2
        fi
        if ! [[ "$steam_signatures" =~ ^[0-9A-Fa-f]{2}(,[0-9A-Fa-f]{2})*$ ]]; then
            echo "ERROR: ip_l4d2_a2s_filters: STEAM_GROUP_SIGNATURES must be comma-separated hex bytes (example: 69,00)"
            return 2
        fi
    fi

    if ! [[ "${L4D2_GAMESERVER_UDP_PORTS}" =~ ^[0-9]+(:[0-9]+)?(,[0-9]+(:[0-9]+)?)*$ ]]; then
        echo "ERROR: ip_l4d2_a2s_filters: invalid L4D2_GAMESERVER_UDP_PORTS format"
        return 2
    fi

    if ! [[ "${L4D2_SOURCETV_UDP_PORTS}" =~ ^[0-9]+(:[0-9]+)?(,[0-9]+(:[0-9]+)?)*$ ]]; then
        echo "ERROR: ip_l4d2_a2s_filters: invalid L4D2_SOURCETV_UDP_PORTS format"
        return 2
    fi
}

ip_70_l4d2_a2s_filters_ensure_chain() {
    local chain="$1"

    iptables -N "$chain" 2>/dev/null || iptables -F "$chain"
}

ip_70_l4d2_a2s_filters_add_log_and_terminal() {
    local chain="$1"
    local prefix="$2"
    local terminal="$3"

    iptables -A "$chain" -m limit --limit 60/min --limit-burst 20 -j LOG --log-prefix "$prefix" --log-level 4
    iptables -A "$chain" -j "$terminal"
}

ip_70_l4d2_a2s_filters_add_hashlimit_or_accept() {
    local chain="$1"
    local rate="$2"
    local burst="$3"
    local prefix="$4"
    local terminal="$5"
    shift 5

    if ip_70_l4d2_a2s_filters_limit_disabled "$rate" "$burst"; then
        iptables -A "$chain" -j ACCEPT
        return 0
    fi

    iptables -A "$chain" "$@" -j ACCEPT
    ip_70_l4d2_a2s_filters_add_log_and_terminal "$chain" "$prefix" "$terminal"
}

ip_70_l4d2_a2s_filters_apply_chains() {
    local chain
    for chain in \
        OOB_GLOBAL_LIMIT OOB_GLOBAL_LIMIT_SOURCETV A2S_LIMITS A2S_PLAYERS_LIMITS A2S_RULES_LIMITS STEAM_GROUP_LIMITS \
        l4d2loginfilter; do
        ip_70_l4d2_a2s_filters_ensure_chain "$chain"
    done

    # RETURN keeps the existing class limit in force after the aggregate check.
    iptables -A OOB_GLOBAL_LIMIT -m hashlimit --hashlimit-upto "${L4D2_OOB_GLOBAL_RATE}/sec" --hashlimit-burst "$L4D2_OOB_GLOBAL_BURST" --hashlimit-mode dstport --hashlimit-name L4D2OOBGLOBAL --hashlimit-htable-expire 5000 -j RETURN
    iptables -A OOB_GLOBAL_LIMIT -j DROP
    iptables -A OOB_GLOBAL_LIMIT_SOURCETV -m hashlimit --hashlimit-upto "${SOURCETV_OOB_GLOBAL_RATE}/sec" --hashlimit-burst "$SOURCETV_OOB_GLOBAL_BURST" --hashlimit-mode dstport --hashlimit-name L4D2OOBGLOBALTV --hashlimit-htable-expire 5000 -j RETURN
    iptables -A OOB_GLOBAL_LIMIT_SOURCETV -j DROP

    ip_70_l4d2_a2s_filters_add_hashlimit_or_accept A2S_LIMITS "$A2S_INFO_RATE" "$A2S_INFO_BURST" "$LOG_PREFIX_A2S_INFO" DROP -m hashlimit --hashlimit-upto "${A2S_INFO_RATE}/sec" --hashlimit-burst "$A2S_INFO_BURST" --hashlimit-mode srcip,dstport --hashlimit-name A2SFilter --hashlimit-htable-expire 5000

    ip_70_l4d2_a2s_filters_add_hashlimit_or_accept A2S_PLAYERS_LIMITS "$A2S_PLAYERS_RATE" "$A2S_PLAYERS_BURST" "$LOG_PREFIX_A2S_PLAYERS" DROP -m hashlimit --hashlimit-upto "${A2S_PLAYERS_RATE}/sec" --hashlimit-burst "$A2S_PLAYERS_BURST" --hashlimit-mode srcip,dstport --hashlimit-name A2SPlayersFilter --hashlimit-htable-expire 5000

    ip_70_l4d2_a2s_filters_add_hashlimit_or_accept A2S_RULES_LIMITS "$A2S_RULES_RATE" "$A2S_RULES_BURST" "$LOG_PREFIX_A2S_RULES" DROP -m hashlimit --hashlimit-upto "${A2S_RULES_RATE}/sec" --hashlimit-burst "$A2S_RULES_BURST" --hashlimit-mode srcip,dstport --hashlimit-name A2SRulesFilter --hashlimit-htable-expire 5000

    ip_70_l4d2_a2s_filters_add_hashlimit_or_accept STEAM_GROUP_LIMITS "$STEAM_GROUP_RATE" "$STEAM_GROUP_BURST" "$LOG_PREFIX_STEAM_GROUP" DROP -m hashlimit --hashlimit-upto "${STEAM_GROUP_RATE}/sec" --hashlimit-burst "$STEAM_GROUP_BURST" --hashlimit-mode srcip,dstport --hashlimit-name STEAMGROUPFilter --hashlimit-htable-expire 5000

    if ip_70_l4d2_a2s_filters_limit_disabled "$L4D2_LOGIN_RATE" "$L4D2_LOGIN_BURST"; then
        iptables -A l4d2loginfilter -j ACCEPT
    else
        iptables -A l4d2loginfilter -m hashlimit --hashlimit-upto "${L4D2_LOGIN_RATE}/sec" --hashlimit-burst "$L4D2_LOGIN_BURST" --hashlimit-mode srcip,dstip,dstport --hashlimit-name L4D2CONNECTPROTECT --hashlimit-htable-expire 1000 --hashlimit-htable-max 1048576 -m u32 --u32 '0>>22&0x3C@13=0x636f6e6e && 0>>22&0x3C@17>>8=0x656374' -j ACCEPT
        iptables -A l4d2loginfilter -m hashlimit --hashlimit-upto "${L4D2_LOGIN_RATE}/sec" --hashlimit-burst "$L4D2_LOGIN_BURST" --hashlimit-mode srcip,dstip,dstport --hashlimit-name L4D2RESERVEPROTECT --hashlimit-htable-expire 1000 --hashlimit-htable-max 1048576 -m u32 --u32 '0>>22&0x3C@13=0x72657365 && 0>>22&0x3C@17>>8=0x727665' -j ACCEPT
        iptables -A l4d2loginfilter -m u32 --u32 '0>>22&0x3C@13=0x636f6e6e && 0>>22&0x3C@17>>8=0x656374' -m limit --limit 60/min --limit-burst 20 -j LOG --log-prefix "$LOG_PREFIX_L4D2_CONNECT" --log-level 4
        iptables -A l4d2loginfilter -m u32 --u32 '0>>22&0x3C@13=0x72657365 && 0>>22&0x3C@17>>8=0x727665' -m limit --limit 60/min --limit-burst 20 -j LOG --log-prefix "$LOG_PREFIX_L4D2_RESERVE" --log-level 4
        iptables -A l4d2loginfilter -j DROP
    fi
}

ip_70_l4d2_a2s_filters_apply_for_chain() {
    local chain="$1"
    local target_ports
    local steam_signatures_csv steam_sig
    local -a steam_signatures
    target_ports="${L4D2_GAMESERVER_UDP_PORTS},${L4D2_SOURCETV_UDP_PORTS}"
    target_ports="${target_ports//,,/,}"
    target_ports="${target_ports#,}"
    target_ports="${target_ports%,}"

    iptables -A "$chain" -p udp -m multiport --dports "$L4D2_GAMESERVER_UDP_PORTS" -m u32 --u32 '0>>22&0x3C@4>>16&0xFFFF=13:2500 && 0>>22&0x3C@8=0xFFFFFFFF' -j OOB_GLOBAL_LIMIT
    iptables -A "$chain" -p udp -m multiport --dports "$L4D2_SOURCETV_UDP_PORTS" -m u32 --u32 '0>>22&0x3C@4>>16&0xFFFF=13:2500 && 0>>22&0x3C@8=0xFFFFFFFF' -j OOB_GLOBAL_LIMIT_SOURCETV

    iptables -A "$chain" -p udp -m multiport --dports "$target_ports" -m u32 --u32 '0>>22&0x3C@8=0xFFFFFFFF && 0>>22&0x3C@12>>24=0x54' -j A2S_LIMITS
    iptables -A "$chain" -p udp -m multiport --dports "$target_ports" -m u32 --u32 '0>>22&0x3C@8=0xFFFFFFFF && 0>>22&0x3C@12>>24=0x55' -j A2S_PLAYERS_LIMITS
    iptables -A "$chain" -p udp -m multiport --dports "$target_ports" -m u32 --u32 '0>>22&0x3C@8=0xFFFFFFFF && 0>>22&0x3C@12>>24=0x56' -j A2S_RULES_LIMITS

    if [ "${ENABLE_STEAM_GROUP_FILTER}" = "true" ]; then
        steam_signatures_csv="${STEAM_GROUP_SIGNATURES//[[:space:]]/}"
        IFS=',' read -r -a steam_signatures <<< "$steam_signatures_csv"
        for steam_sig in "${steam_signatures[@]}"; do
            [ -z "$steam_sig" ] && continue
            steam_sig="${steam_sig^^}"
            case "$steam_sig" in
                54|55|56|71) continue ;;
            esac
            iptables -A "$chain" -p udp -m multiport --dports "$target_ports" -m u32 --u32 "0>>22&0x3C@8=0xFFFFFFFF && 0>>22&0x3C@12>>24=0x${steam_sig}" -j STEAM_GROUP_LIMITS
        done
    fi

    iptables -A "$chain" -p udp -m multiport --dports "$L4D2_GAMESERVER_UDP_PORTS" -m u32 --u32 '0>>22&0x3C@4>>16&0xFFFF=1:50' -m u32 --u32 '0>>22&0x3C@8=0xFFFFFFFF && 0>>22&0x3C@12>>24=0x71' -j l4d2loginfilter
}

ip_70_l4d2_a2s_filters_apply() {
    ip_70_l4d2_a2s_filters_apply_chains

    if [ "$TYPECHAIN" -eq 0 ] || [ "$TYPECHAIN" -eq 2 ]; then
        ip_70_l4d2_a2s_filters_apply_for_chain INPUT
    fi

    if [ "$TYPECHAIN" -eq 1 ] || [ "$TYPECHAIN" -eq 2 ]; then
        iptables -N DOCKER-USER 2>/dev/null || true
        ip_70_l4d2_a2s_filters_apply_for_chain DOCKER-USER
    fi
}
