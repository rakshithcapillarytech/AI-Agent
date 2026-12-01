#!/usr/bin/env bash
# Check the values Capillary gave you BEFORE you write any code.
#   1. Save this as check-hydra-values.sh and fill in your values between the single quotes below (leave a value empty to skip it).
#      Keep the single quotes: they keep characters such as $ exactly as you pasted them.
#   2. Run:  bash check-hydra-values.sh      (macOS, Linux, WSL or Git Bash; needs openssl and curl)
# Nothing is uploaded. The only network traffic is an HTTPS connection to your Base URL(s). Secrets are never printed.

ACCOUNT_ID=''             # Account Id (Source Account Id of your MAPP_SDK channel)
BASE_URL=''               # Base URL, for example https://mapp-xxxcrm.api.capillarytech.com/
SSL_PUBLIC_KEY=''         # SSL public key (mobile apps only)
ORG_ID=''                 # Org Id
GAMIFICATION_KEY=''       # Gamification write key (a secret: stays on this machine)
GAMIFICATION_REGION=''    # IN, US or ME
GAMIFICATION_BASE_URL=''  # Gamification Base URL
APPLICATION_ID=''         # Android application ID (package name) you sent to Capillary
APP_SHA256=''             # Android app signature (SHA256) you sent to Capillary
BUNDLE_ID=''              # iOS bundle ID you sent to Capillary

# --- filled in for your setup: do not edit below this line -------------------------------------
REQUIRED="__REQUIRED__"
EXPECTED_HOST="__EXPECTED_HOST__"
KNOWN_HOSTS="__KNOWN_HOSTS__"
OFFLINE="${HYDRA_CHECK_OFFLINE:-}"

fails=0
warns=0
say() {
  printf '%-5s %-22s %s\n' "$1" "$2" "$3"
  case "$1" in FAIL) fails=$((fails + 1)) ;; WARN) warns=$((warns + 1)) ;; esac
}
if [ -z "$OFFLINE" ] && ! { command -v curl >/dev/null 2>&1 && command -v openssl >/dev/null 2>&1; }; then
  OFFLINE=1
  say WARN SETUP "curl or openssl was not found: the checks that need the network (Base URL, SSL key, gamification URL) are skipped"
fi
needed() { case " $REQUIRED " in *" $1 "*) return 0 ;; esac; return 1; }
host_of() { printf '%s' "$1" | sed -e 's#^[A-Za-z]*://##' -e 's#[/:?].*$##'; }

# Is the value present and free of copy-paste mistakes? Returns 1 (after saying why) when it is not usable.
start() {
  if [ -z "$2" ]; then
    if needed "$1"; then say FAIL "$1" "missing: your setup needs it"; else say SKIP "$1" "not set"; fi
    return 1
  fi
  case "$2" in
    *[[:space:]]*) say FAIL "$1" "contains a space or a line break"; return 1 ;;
    *\"* | *\'* | *\`*) say FAIL "$1" "contains a quote character"; return 1 ;;
    *'{{'* | *'<'* | *'>'* | *YOUR_* | *your_* | *MY_* | *xxxx* | *XXXX*) say FAIL "$1" "still looks like a placeholder"; return 1 ;;
  esac
  return 0
}

# Can we reach this host over HTTPS with a certificate your machine trusts? (A company proxy that re-signs HTTPS breaks pinning.)
reach() {
  errfile=$(mktemp)
  curl -sS -o /dev/null --max-time 15 "https://$2/" 2>"$errfile"
  code=$?
  err=$(tr '\n' ' ' <"$errfile" 2>/dev/null)
  rm -f "$errfile"
  case "$code" in
    0) say PASS "$1" "$2 answers over HTTPS with a trusted certificate"; return 0 ;;
    60 | 35 | 51 | 58 | 59) say FAIL "$1" "$2: certificate not trusted by this machine (a proxy or antivirus re-signing HTTPS?): $err"; return 1 ;;
    6 | 7 | 28) say FAIL "$1" "$2 is unreachable from this machine (DNS, firewall or VPN?): $err"; return 1 ;;
    *) say WARN "$1" "$2: connection problem (curl exit $code): $err"; return 1 ;;
  esac
}

cert=""
pin=""
expected_pin_host=""

# --- Base URL: right cluster, reachable, certificate valid ---------------------------------------
if start BASE_URL "$BASE_URL"; then
  case "$BASE_URL" in https://*) ;; *) say FAIL BASE_URL "must start with https://" ;; esac
  host=$(host_of "$BASE_URL")
  if [ -n "$KNOWN_HOSTS" ]; then
    case " $KNOWN_HOSTS " in
      *" $host "*)
        say PASS BASE_URL "$host is a Capillary cluster endpoint"
        if [ -n "$EXPECTED_HOST" ] && [ "$host" != "$EXPECTED_HOST" ]; then
          say WARN BASE_URL "this is not the cluster you chose in the portal ($EXPECTED_HOST): is it the right one for your org?"
        fi
        ;;
      *) say FAIL BASE_URL "$host is not one of Capillary's cluster endpoints ($KNOWN_HOSTS)" ;;
    esac
  fi
  if [ -z "$OFFLINE" ]; then
    if reach BASE_URL "$host"; then
      cert=$(echo | openssl s_client -connect "$host:443" -servername "$host" 2>/dev/null | openssl x509 2>/dev/null)
      if [ -n "$cert" ]; then
        pin=$(printf '%s\n' "$cert" | openssl x509 -pubkey -noout 2>/dev/null | openssl pkey -pubin -outform der 2>/dev/null | openssl dgst -sha256 -binary | openssl base64)
        expected_pin_host="$host"
        if ! printf '%s\n' "$cert" | openssl x509 -noout -checkend 0 >/dev/null 2>&1; then
          say FAIL BASE_URL "the certificate of $host has EXPIRED ($(printf '%s\n' "$cert" | openssl x509 -noout -enddate))"
        elif ! printf '%s\n' "$cert" | openssl x509 -noout -checkend 2592000 >/dev/null 2>&1; then
          say WARN BASE_URL "the certificate of $host expires within 30 days ($(printf '%s\n' "$cert" | openssl x509 -noout -enddate)): expect a new SSL key soon"
        fi
      fi
    fi
  fi
fi

# --- SSL public key: must be the key your endpoint serves right now ------------------------------
if start SSL_PUBLIC_KEY "$SSL_PUBLIC_KEY"; then
  if ! printf '%s' "$SSL_PUBLIC_KEY" | grep -Eq '^[A-Za-z0-9+/]{43}=$'; then
    say FAIL SSL_PUBLIC_KEY "not a 44-character base64 SHA-256 key"
  elif [ -z "$pin" ]; then
    say WARN SSL_PUBLIC_KEY "format is fine, but it was not compared with the endpoint (offline, no valid Base URL, or the endpoint was unreachable)"
  elif [ "$pin" = "$SSL_PUBLIC_KEY" ]; then
    say PASS SSL_PUBLIC_KEY "matches the key $expected_pin_host serves right now"
  else
    say FAIL SSL_PUBLIC_KEY "does NOT match what $expected_pin_host serves now (live key: $pin). Ask your Capillary contact for the current key, or generate it with the SSL key steps in this guide. (On a company network, a proxy that re-signs HTTPS can also cause this.)"
  fi
fi

# --- Org Id and Account Id: only their form can be checked here -----------------------------------
if start ORG_ID "$ORG_ID"; then
  case "$ORG_ID" in
    *[!0-9]*) say WARN ORG_ID "not all digits (Capillary's examples are numbers); check you copied the Org Id, not something else" ;;
    *) say PASS ORG_ID "looks like an Org Id (${#ORG_ID} digits)" ;;
  esac
fi
if start ACCOUNT_ID "$ACCOUNT_ID"; then
  say INFO ACCOUNT_ID "set (${#ACCOUNT_ID} characters). Capillary does not document its format, so only starting the SDK can prove it"
fi

# --- Gamification ----------------------------------------------------------------------------------
if start GAMIFICATION_KEY "$GAMIFICATION_KEY"; then
  say INFO GAMIFICATION_KEY "set (${#GAMIFICATION_KEY} characters, not shown). Only the gamification SDK start can prove it"
fi
if start GAMIFICATION_REGION "$GAMIFICATION_REGION"; then
  case "$(printf '%s' "$GAMIFICATION_REGION" | tr '[:lower:]' '[:upper:]')" in
    IN | US | ME) say PASS GAMIFICATION_REGION "$GAMIFICATION_REGION is a valid gamification region" ;;
    *) say FAIL GAMIFICATION_REGION "must be IN, US or ME" ;;
  esac
fi
if start GAMIFICATION_BASE_URL "$GAMIFICATION_BASE_URL"; then
  case "$GAMIFICATION_BASE_URL" in
    https://*) [ -z "$OFFLINE" ] && reach GAMIFICATION_BASE_URL "$(host_of "$GAMIFICATION_BASE_URL")" ;;
    *) say FAIL GAMIFICATION_BASE_URL "must start with https://" ;;
  esac
fi

# --- What you registered with Capillary: must match your app exactly -----------------------------
if start APPLICATION_ID "$APPLICATION_ID"; then
  if printf '%s' "$APPLICATION_ID" | grep -Eq '^[A-Za-z][A-Za-z0-9_]*(\.[A-Za-z][A-Za-z0-9_]*)+$'; then
    say PASS APPLICATION_ID "well-formed Android application ID"
    gs=$(find . -maxdepth 5 -name google-services.json -not -path '*/node_modules/*' 2>/dev/null | head -1)
    if [ -n "$gs" ]; then
      if sed -n 's/.*"package_name"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' "$gs" | grep -Fxq "$APPLICATION_ID"; then
        say PASS APPLICATION_ID "matches package_name in $gs"
      else
        say FAIL APPLICATION_ID "is not the package_name in $gs: Firebase and Capillary must use the same application ID"
      fi
    fi
  else
    say FAIL APPLICATION_ID "not a valid application ID (example: com.example.app)"
  fi
fi
if start APP_SHA256 "$APP_SHA256"; then
  if printf '%s' "$APP_SHA256" | grep -Eq '^([0-9A-Fa-f]{2}:){31}[0-9A-Fa-f]{2}$|^[0-9A-Fa-f]{64}$'; then
    say PASS APP_SHA256 "well-formed SHA-256 (use the one of the build you will actually run)"
  else
    say FAIL APP_SHA256 "not a SHA-256: expected 32 hex pairs like AB:CD:... (copy the SHA256 line, not SHA1)"
  fi
fi
if start BUNDLE_ID "$BUNDLE_ID"; then
  if printf '%s' "$BUNDLE_ID" | grep -Eq '^[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+$'; then
    say PASS BUNDLE_ID "well-formed iOS bundle ID"
    plist=$(find . -maxdepth 6 -name GoogleService-Info.plist -not -path '*/node_modules/*' -not -path '*/Pods/*' 2>/dev/null | head -1)
    if [ -n "$plist" ]; then
      if grep -A1 '<key>BUNDLE_ID</key>' "$plist" | sed -n 's#.*<string>\(.*\)</string>.*#\1#p' | grep -Fxq "$BUNDLE_ID"; then
        say PASS BUNDLE_ID "matches BUNDLE_ID in $plist"
      else
        say FAIL BUNDLE_ID "is not the BUNDLE_ID in $plist: Firebase and Capillary must use the same bundle ID"
      fi
    fi
  else
    say FAIL BUNDLE_ID "not a valid bundle ID (example: com.example.app)"
  fi
fi

echo
if [ "$fails" -gt 0 ]; then
  echo "$fails problem(s) to fix before you integrate ($warns warning(s))."
  exit 1
fi
echo "No problems found ($warns warning(s)). Account Id, Org Id and the gamification key can only be proven by starting the SDK: do the Verification step next."
exit 0
