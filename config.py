#!/usr/bin/env python3
"""One place that reads .env.

Settings were drifting into three different homes: the Slack webhook in .env,
the BigQuery billing project in ambient `gcloud config` state, and the corpus
table in its own bq_table.txt. Ambient state is the worst of the three -- a
query silently bills whichever project gcloud happens to point at, which is
invisible until it is someone else's invoice.

A real environment variable always beats the file, so CI or a one-off
`BQ_BILLING_PROJECT=other python3 ...` works without editing anything.

    from config import env, require
    project = env("BQ_BILLING_PROJECT")
"""
import os

HERE = os.path.dirname(os.path.abspath(__file__))
ENV_FILE = os.path.join(HERE, ".env")

# Keys that must never be echoed, logged, or put in an error message.
SECRET_KEYS = {"SLACK_WEBHOOK_URL", "SERPAPI_KEY", "OPENALEX_API_KEY"}

_cache = None


def load(path=None, refresh=False):
    """Parse .env into a dict. Values may be quoted; comments and blanks skip."""
    global _cache
    if _cache is not None and not refresh and path is None:
        return _cache
    out = {}
    p = path or ENV_FILE
    if os.path.exists(p):
        for line in open(p):
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            out[k.strip()] = v.strip().strip('"').strip("'")
    # process environment wins, so nothing needs editing to override
    for k in list(out) + ["SLACK_WEBHOOK_URL", "SLACK_ENABLED",
                          "BQ_BILLING_PROJECT", "BQ_TABLE", "SERPAPI_KEY", "OPENALEX_API_KEY"]:
        if os.environ.get(k):
            out[k] = os.environ[k]
    if path is None:
        _cache = out
    return out


def env(key, default=""):
    return load().get(key, default)


def require(key, hint=""):
    """Fetch a setting or fail with a message that names the fix.

    Never includes the value in the error: `require('SLACK_WEBHOOK_URL')`
    failing must not print a half-set webhook into a log.
    """
    v = load().get(key, "")
    if not v:
        raise RuntimeError(
            f"{key} is not set — add it to {ENV_FILE}"
            + (f" ({hint})" if hint else ""))
    return v


def redacted(key):
    """A value safe to print: secrets become a shape, not a secret."""
    v = load().get(key, "")
    if not v:
        return "(unset)"
    if key in SECRET_KEYS:
        return f"<set, {len(v)} chars, host {v.split('/')[2] if '//' in v else '?'}>"
    return v


if __name__ == "__main__":
    keys = ["SLACK_WEBHOOK_URL", "SLACK_ENABLED", "BQ_BILLING_PROJECT", "BQ_TABLE"]
    print(f"reading {ENV_FILE}")
    for k in keys:
        print(f"  {k:<22} {redacted(k)}")
