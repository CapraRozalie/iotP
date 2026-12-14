#!/usr/bin/env bash
# Prepare a machine to run the stack with Docker Compose.
#
#   scripts/setup.sh           create what is missing (may ask for your sudo password), then check
#   scripts/setup.sh --check   only check; exit 1 if something would break `docker compose up`
#
# Safe to run any number of times: it never overwrites .env or existing data.
set -euo pipefail

cd "$(dirname "$0")/.."

TB_UID=799                       # ThingsBoard runs as this uid inside its container
TB_DATA="${HOME}/.mytb-data"     # must match docker-compose.yml
TB_LOGS="${HOME}/.mytb-logs"
OUT_DIR="waste_station_data"

check_only=false
[[ "${1:-}" == "--check" ]] && check_only=true

errors=0
ok()   { printf '  \033[32mok\033[0m    %s\n' "$*"; }
warn() { printf '  \033[33mwarn\033[0m  %s\n' "$*"; }
fail() { printf '  \033[31mFAIL\033[0m  %s\n' "$*"; errors=$((errors + 1)); }
# shellcheck disable=SC2012  # one known path; find -printf does not exist on macOS
owner_uid() { ls -nd "$1" | awk '{print $3}'; }
env_value() { sed -n "s/^$1=//p" .env | tail -n 1; }

# --- create ----------------------------------------------------------------------------
if ! $check_only; then
    echo "Setting up:"
    if [[ ! -f .env ]]; then
        cp .env.example .env
        ok "created .env from .env.example - edit it next"
    fi

    for dir in "$TB_DATA" "$TB_LOGS"; do
        if [[ ! -d "$dir" ]]; then
            mkdir -p "$dir"
            ok "created $dir"
        fi
        if [[ "$(owner_uid "$dir")" != "$TB_UID" ]]; then
            echo "  ...   $dir must be owned by ThingsBoard's uid $TB_UID (needs sudo)"
            sudo chown -R "$TB_UID:$TB_UID" "$dir"
            ok "chown $TB_UID:$TB_UID $dir"
        fi
    done

    # If Docker creates this bind-mount source itself it is owned by root and the
    # collector (running as your uid) cannot write the XML.
    if [[ ! -d "$OUT_DIR" ]]; then
        mkdir -p "$OUT_DIR"
        ok "created $OUT_DIR/"
    fi
    echo
fi

# --- check -----------------------------------------------------------------------------
echo "Checking:"

if ! command -v docker >/dev/null 2>&1; then
    fail "docker is not installed"
elif ! docker compose version >/dev/null 2>&1; then
    fail "the Docker Compose plugin is missing ('docker compose version' fails)"
elif ! docker info >/dev/null 2>&1; then
    fail "cannot talk to the Docker daemon (is it running? are you in the 'docker' group?)"
else
    ok "docker and docker compose available"
    context="$(docker context show 2>/dev/null || echo default)"
    if [[ "$(uname -s)" == "Linux" && "$context" == desktop* ]]; then
        fail "Docker context is '$context' (Docker Desktop): ThingsBoard cannot use its data
        folder there. Run: docker context use default"
    fi
fi

if [[ ! -f .env ]]; then
    fail ".env is missing - run: make setup"
else
    key="$(env_value GOLEMIO_API_KEY)"
    if [[ -z "$key" || "$key" == your-* ]]; then
        fail "GOLEMIO_API_KEY is not set in .env (get one at https://api.golemio.cz/api-keys)"
    else
        ok "GOLEMIO_API_KEY set"
    fi
    token="$(env_value TB_GATEWAY_TOKEN)"
    if [[ -z "$token" || "$token" == your-* ]]; then
        warn "TB_GATEWAY_TOKEN not set yet: the collector only writes XML until you create the
        gateway device in ThingsBoard and put its token in .env (README, Quick start step 3)"
    else
        ok "TB_GATEWAY_TOKEN set"
    fi
fi

for dir in "$TB_DATA" "$TB_LOGS"; do
    if [[ ! -d "$dir" ]]; then
        fail "$dir is missing - run: make setup"
    elif [[ "$(owner_uid "$dir")" != "$TB_UID" ]]; then
        fail "$dir is owned by uid $(owner_uid "$dir"), ThingsBoard needs $TB_UID - run: make setup"
    else
        ok "$dir owned by $TB_UID"
    fi
done

if [[ ! -d "$OUT_DIR" ]]; then
    fail "$OUT_DIR/ is missing - run: make setup"
elif [[ ! -w "$OUT_DIR" ]]; then
    fail "$OUT_DIR/ is not writable by you - run: sudo chown $(id -u):$(id -g) $OUT_DIR"
else
    ok "$OUT_DIR/ writable"
fi

echo
if ((errors > 0)); then
    echo "$errors problem(s) left - fix them, then run 'make up'."
    # During setup, an unfinished .env is the normal next step, not an error.
    $check_only && exit 1
    exit 0
fi
if $check_only; then
    echo "All good."
else
    echo "Ready. Next: make up   (then follow README, Quick start step 3)"
fi
