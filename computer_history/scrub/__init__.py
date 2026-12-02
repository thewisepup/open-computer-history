"""Secret scrubbing for signal text: each secret becomes a typed marker such as [secret:github-pat].

gitleaks.toml   gitleaks v8.30.1's rules, vendored (MIT, gitleaks-LICENSE.txt)
    |
gitleaks.py     those rules run through Python's re: keyword prefilter, regex,
    |           secret group, entropy floor, allowlists and stopwords
url.py          the two gaps gitleaks leaves: a URL's user-info and
    |           secret-named query parameters
markers.py      the spans both find, replaced by typed markers
    |
scrubber.py     scrub_secrets: one text in, the scrubbed text out; scrub_capped
                also cuts it to a cap without leaving part of a secret
"""

from computer_history.scrub.scrubber import scrub_capped, scrub_secrets

__all__ = ["scrub_capped", "scrub_secrets"]
