#!/bin/sh
set -eu
host=wishlist.alchemmist.xyz
for row in home:109.173.40.247 moscow:91.189.82.238 nl:109.120.141.60; do
  site=${row%:*}
  ip=${row#*:}
  if curl --noproxy '*' --resolve "$host:443:$ip" --silent --show-error --max-time 5 \
      --output /dev/null --write-out '%{http_code} %{content_type}\n' "https://$host/" | grep -Eq '^200 text/html(;|$)'; then
    printf '%s up\n' "$site"
  else
    printf '%s down\n' "$site"
  fi
done
