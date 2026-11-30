# Source from an interactive WSL shell whose Windows Herdr core predates the WSLENV setting.
if [ -n "${WSL_DISTRO_NAME:-}" ] && [ -z "${HC_TERMINAL_ID:-}" ]; then
    # cmd's SET prints only names matching the prefix. Accept exactly one Herdr terminal ID.
    _herdr_windows_id=$(command cmd.exe /d /c set HC_TERMINAL_ID 2>/dev/null | tr -d '\r')
    case $_herdr_windows_id in
        HC_TERMINAL_ID=t[0-9a-z]*)
            _herdr_windows_id=${_herdr_windows_id#HC_TERMINAL_ID=}
            case $_herdr_windows_id in
                *[!0-9a-z]*) ;;
                *) export HC_TERMINAL_ID="$_herdr_windows_id" ;;
            esac
            ;;
    esac
    unset _herdr_windows_id
fi
