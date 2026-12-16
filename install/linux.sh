#!/usr/bin/env bash
# Install as the Linux user who runs OpenCode. No system Python modifications.
set -euo pipefail
cd "$(dirname "$0")/.."
if [[ $# != 1 || ( "$1" != TEST && "$1" != PROD ) ]]; then
    echo "Использование: bash install/linux.sh TEST|PROD" >&2
    exit 2
fi
[[ "$(uname -s)" == Linux ]] || { echo "Требуется Linux" >&2; exit 1; }
export PATH="$HOME/.local/bin:$PATH"
if ! command -v uv >/dev/null; then
    echo "Устанавливаю uv в ~/.local/bin"
    curl -fsSL https://astral.sh/uv/install.sh | UV_UNMANAGED_INSTALL="$HOME/.local/bin" sh
fi

install_env() {
    local env=$1
    shift
    if [[ ! -x "$env/bin/python" ]]; then
        uv venv --python 3.12 "$env"
    fi
    "$env/bin/python" -c 'import sys; sys.exit(0 if sys.version_info[:2]==(3,12) else "Нужно окружение Python 3.12: "+sys.prefix)'
    uv pip install --python "$env/bin/python" "$@"
    uv pip check --python "$env/bin/python"
}

install_env .venv-analytics -r analytics/requirements.txt
install_env .venv-markitdown 'markitdown-mcp==0.0.1a9'
export PATH="$PWD/.venv-markitdown/bin:$PATH"
export GX_ANALYTICS_ENABLED=false EVIDENTLY_DISABLE_TELEMETRY=1 DO_NOT_TRACK=1
.venv-analytics/bin/python - <<'PY'
import duckdb, polars, pandas, ruptures, statsmodels.api, pyod.models.iforest
import great_expectations, evidently, dowhy, mcp
from analytics.server import factors
answer = factors({"previous":dict(qty=70,rev=70000,cost=49000,gp=21000),
                  "current":dict(qty=49,rev=46550,cost=39200,gp=7350)})
if answer != dict(volume=-6300,price=-2450,cost=-4900,residual=0):
    raise SystemExit("Ошибка контрольного расчёта")
print("Импорт библиотек и контрольный расчёт ВП: OK")
PY
.venv-analytics/bin/python analytics/configure.py --environment "$1"
echo "Готово. Из каталога проекта проверьте: opencode mcp list"
