#!/usr/bin/env bash
# Refresh adva_mcp translations after changing any text: re-export the template from the demo DB,
# merge it into every language and fail while a text is untranslated or fuzzy.
#   ./i18n.sh            check (exit 1 = something to translate)
#   ./i18n.sh fr ja      also start these languages
# ponytail: needs the demo running (docker compose up -d) and gettext (msgmerge) on the host.
set -euo pipefail
cd "$(dirname "$0")"
I18N=../adva_mcp/i18n
LANGS=(es fr de it nl pt_BR zh_CN "$@")

docker compose run --rm -T odoo odoo -d mcp_demo -u adva_mcp --stop-after-init --http-port=8097 >/dev/null 2>&1
docker compose run --rm -T --entrypoint sh odoo -c "
  printf '[options]\ndb_host=db\ndb_user=odoo\ndb_password=odoo\naddons_path=/mnt/extra-addons,/usr/lib/python3/dist-packages/odoo/addons\n' > /tmp/o.conf
  odoo -c /tmp/o.conf -d mcp_demo --i18n-export=/tmp/adva_mcp.po --modules=adva_mcp --stop-after-init >/dev/null 2>&1 && cat /tmp/adva_mcp.po" > /tmp/adva_mcp.pot.new
# Odoo 12 exports only .po/.csv/.tgz: a .po with no language is the template; never overwrite it with an empty export
test -s /tmp/adva_mcp.pot.new || { echo "export failed" >&2; exit 2; }
mv /tmp/adva_mcp.pot.new "$I18N/adva_mcp.pot"

todo=0
for lang in "${LANGS[@]}"; do
  po="$I18N/$lang.po"
  if [ ! -f "$po" ]; then
    msginit --no-translator --locale="$lang" --input="$I18N/adva_mcp.pot" --output-file="$po" >/dev/null 2>&1
  else
    msgmerge --quiet --update --backup=none --no-fuzzy-matching "$po" "$I18N/adva_mcp.pot"
  fi
  msgattrib --no-obsolete --output-file="$po" "$po"
  stats=$(msgfmt --check --statistics -o /dev/null "$po" 2>&1)
  echo "$lang: $stats"
  case "$stats" in *untranslated*|*fuzzy*) todo=1 ;; esac
done
exit $todo
