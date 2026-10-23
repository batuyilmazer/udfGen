#!/usr/bin/env bash
# Usage: scripts/smoke_test.sh BASE_URL file.docx [file.rtf]
# Checks health, then converts each file through the public API and validates the .udf.
set -euo pipefail
base="$1"; shift
jar="$(mktemp)"
trap 'rm -f "$jar" out.udf' EXIT

for i in $(seq 1 30); do
  curl -fsS "$base/healthz" >/dev/null 2>&1 && break
  sleep 1
done
curl -fsS "$base/healthz"; echo

curl -fsS -c "$jar" -o /dev/null "$base/"
token="$(awk '$6 == "udf_csrf" {print $7}' "$jar")"
[ -n "$token" ] || { echo "no CSRF cookie"; exit 1; }

for file in "$@"; do
  status="$(curl -sS -b "$jar" -H "X-CSRF-Token: $token" -F "file=@$file" -o out.udf -w '%{http_code}' "$base/api/convert")"
  if [ "$status" != "200" ]; then
    echo "conversion of $file failed with HTTP $status"; cat out.udf; echo; exit 1
  fi
  python3 - "$file" <<'PY'
import sys, zipfile
xml = zipfile.ZipFile("out.udf").read("content.xml").decode()
assert '<template format_id="1.8"' in xml, "not a UDF"
print(f"{sys.argv[1]}: OK ({len(xml)} bytes of content.xml)")
PY
done
