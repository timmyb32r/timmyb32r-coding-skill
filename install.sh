#!/bin/sh
# Install the three linked skills together. Never replace a user's copy.
set -eu

fail() {
    printf '%s\n' "$*" >&2
    exit 1
}

[ "$#" -le 1 ] || fail 'Использование: sh install.sh [каталог проекта]'
prefix=${1-"${HOME:?Задай HOME}"}
[ -d "$prefix" ] || fail "Каталог не найден: $prefix"
source_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)/skills
destination=$prefix/.agents/skills
names='timmy-code-style timmy-posd timmy-ui'

# Check the entire set before changing anything, including broken links.
pending=
for name in $names; do
    for file in SKILL.md agents/openai.yaml; do
        [ -s "$source_dir/$name/$file" ] || fail "Неполная копия: $name/$file"
    done
    if [ "$#" -eq 0 ]; then
        legacy=${CODEX_HOME:-"$HOME/.codex"}/skills/$name
        if [ -e "$legacy" ] || [ -L "$legacy" ]; then
            fail "Скилл уже есть в $legacy. Как обновить без дублей — см. docs/usage.md."
        fi
    fi
    target=$destination/$name
    if [ -e "$target" ] || [ -L "$target" ]; then
        if [ ! -L "$target" ] && diff -qr "$source_dir/$name" "$target" >/dev/null; then
            continue
        fi
        fail "Сохранил прежнюю версию в $target. Как обновить — см. docs/usage.md."
    fi
    pending="$pending $name"
done

# Only directories created by this invocation can be rolled back.
created=
rollback() {
    for name in $created; do
        rm -rf -- "$destination/$name"
    done
}
mkdir -p -- "$destination"
trap rollback EXIT
trap 'exit 1' HUP INT TERM
for name in $pending; do
    mkdir -- "$destination/$name"
    created="$created $name"
    cp -R "$source_dir/$name/." "$destination/$name/"
done
trap - EXIT HUP INT TERM
printf 'Все три скилла готовы в %s\n' "$destination"
printf '%s\n' 'В новом чате Codex вызови $timmy-code-style.'
