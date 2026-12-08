#!/bin/bash
# usage: shoot.sh <html> <outdir> [WxH]  -> per-scene stills + sheet.png
CH="${CHROME:-/Applications/Google Chrome.app/Contents/MacOS/Google Chrome}"
H="$1"; O="$2"; WH="${3:-405,720}"; mkdir -p "$O"; N=$(grep -c "^S.push" "$H")
for i in $(seq 0 $((N-1))); do "$CH" --headless=new --disable-gpu --hide-scrollbars --window-size=$WH --force-device-scale-factor=1.5 --virtual-time-budget=4000 --screenshot="$O/s$i.png" "file://$(cd "$(dirname "$H")"; pwd)/$(basename "$H")#scene-$i" >/dev/null 2>&1; done
{ echo '<html><body style="margin:0;background:#000;display:grid;grid-template-columns:repeat(7,1fr);gap:6px;width:2100px">'; for i in $(seq 0 $((N-1))); do echo "<img src=\"s$i.png\" style=\"width:100%\">"; done; echo '</body></html>'; } > "$O/sheet.html"
"$CH" --headless=new --disable-gpu --hide-scrollbars --window-size=2100,1080 --screenshot="$O/sheet.png" "file://$(cd "$O"; pwd)/sheet.html" >/dev/null 2>&1
echo "$O/sheet.png"
