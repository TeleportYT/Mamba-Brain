"""Blank out secrets before anything is indexed, so The Watcher can never quote one back.

Two levels:

* every document: private-key blocks, API tokens, JWTs and password hashes ($1$..., $6$..., $9$...);
* configs and exports (the data formats: device configs, CSV/Excel, JSON/YAML, XML, logs): also the value after
  password / secret / key / community / pre-shared-key and similar, in both CLI form (`enable secret 5 xyz`) and
  key-value form (`"password": "xyz"`, `Password: xyz`).

The secret's value is replaced with `<redacted>`; the key word stays, so "which devices still use a local
password?" can still be answered.
"""

from __future__ import annotations

import re

R = "<redacted>"

_ALWAYS = [
    (re.compile(r"-----BEGIN (?:[A-Z]+ )?PRIVATE KEY-----.*?(?:-----END (?:[A-Z]+ )?PRIVATE KEY-----|\Z)", re.S),
     "-----BEGIN PRIVATE KEY----- " + R + " -----END PRIVATE KEY-----"),  # leakcheck: allow
    (re.compile(r"\b(?:ghp|gho|ghs|ghu)_[A-Za-z0-9]{30,}|\bgithub_pat_[A-Za-z0-9_]{40,}"), R),
    (re.compile(r"\bnvapi-[A-Za-z0-9_-]{30,}"), R),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), R),
    (re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"), R),
    (re.compile(r"\$(?:1|2[aby]?|5|6|8|9|y|sha512|apr1)\$[^\s\"',;]{8,}"), R),  # crypt/IOS/NX-OS hashes
]

_KEY = (r"password|passwd|passphrase|pwd|secret|secret[_-]?key|private[_-]?key|api[_-]?key|apikey|token|"
        r"access[_-]?key|client[_-]?secret|community|snmp[_-]?community|pre-shared-key|psk|shared[_-]?secret|"
        r"key-string|authentication-key|auth-password|priv-password|md5|bind[_-]?password|encryption[_-]?key")
_DATA = [
    # key: value / key=value / "key": "value" (JSON, YAML, INI, CSV rows rendered as "Column: value")
    (re.compile(rf"(?i)(\b(?:{_KEY})\b[\"']?\s*[:=]\s*[\"']?)(?!<redacted>)[^\s\"',;]+"), rf"\1{R}"),
    # prose: "the password is VALUE", "token was VALUE"
    (re.compile(rf"(?i)(\b(?:{_KEY})\s+(?:is|was)\s+[\"'`]?)(?!<redacted>)(?!(?:a|an|the|not|set|stored|kept|in|on|at|from)\b)"
                r"[^\s\"'`,;]+"), rf"\1{R}"),
    # CLI form: [enable] password|secret [0-9] VALUE ; username x ... secret 5 VALUE ; key 7 VALUE
    (re.compile(rf"(?im)(\b(?:{_KEY}|key)\s+(?:(?:0|5|6|7|8|9|encrypted|cipher|plain-text|ascii)\s+)?+)"
                r"(?!<redacted>)(?!\d{1,4}\s*$)(?!(?:is|was|are|chain|config-key|exchange|string|encryption|authentication|generate|zeroize|pubkey-chain)\b)[^\s]+"),
     rf"\1{R}"),
    # snmp-server host 10.0.0.1 [version 2c] COMMUNITY
    (re.compile(r"(?im)^(\s*snmp-server\s+host\s+\S+\s+(?:(?:informs|traps)\s+)?(?:version\s+\S+\s+)?)"
                r"(?!<redacted>)(?!version\b)\S+"), rf"\1{R}"),
]


def redact(text: str, data: bool = False) -> str:
    for rx, rep in _ALWAYS:
        text = rx.sub(rep, text)
    if data:
        for rx, rep in _DATA:
            text = rx.sub(rep, text)
    return text
