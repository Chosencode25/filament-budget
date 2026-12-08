#!/bin/zsh
export PYTHONDONTWRITEBYTECODE=1
launcher_dir=${0:A:h}
filament_python=/Library/Frameworks/Python.framework/Versions/3.12/bin/python3
if [[ ! -x "$filament_python" ]]; then
    filament_python=$(command -v python3) || exit 1
fi
exec "$filament_python" "$launcher_dir/filament_budget.py" "$@"
