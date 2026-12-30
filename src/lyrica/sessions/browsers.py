"""Exact media-session names shared by the desktop and browser companion."""

import re

# Match whole IDs. A Chrome app shortcut or a similarly named process cannot
# claim a browser tab merely by including its name in an application ID.
_NAMES = {
    "chrome": ("chrome", "google chrome", "chrome beta", "chrome dev", "chrome canary",
               "chrome sxs", "com.google.chrome", "com.google.chrome.beta",
               "com.google.chrome.dev", "com.google.chrome.canary"),
    "brave": ("brave", "brave browser", "brave-browser", "brave beta", "brave nightly",
              "com.brave.browser", "com.brave.browser.beta", "com.brave.browser.nightly"),
    "edge": ("msedge", "microsoft edge", "com.microsoft.edgemac",
             "com.microsoft.edgemac.beta", "com.microsoft.edgemac.dev",
             "com.microsoft.edgemac.canary"),
    "opera": ("opera", "opera gx", "operagx", "com.operasoftware.opera",
              "com.operasoftware.operagx"),
    "vivaldi": ("vivaldi", "com.vivaldi.vivaldi"),
    "arc": ("arc", "company.thebrowser.browser"),
    "chromium": ("chromium", "org.chromium.chromium"),
    "firefox": ("firefox", "org.mozilla.firefox", "org.mozilla.firefoxdeveloperedition",
                "org.mozilla.nightly"),
    "safari": ("safari", "com.apple.safari", "com.apple.safaritechnologypreview"),
    "zen": ("zen", "app.zen-browser.zen"),
}
_BY_APP = {name: family for family, names in _NAMES.items() for name in names}
COMPANION_BROWSERS = frozenset(_NAMES) - {"firefox", "safari", "zen"}


def browser_family(app: str) -> str:
    name = app.strip().casefold()
    if name.endswith(".exe"):
        name = name.replace("/", "\\").rsplit("\\", 1)[-1][:-4]
    else:
        name = re.sub(r"\.userdata\.(?:default|profile[0-9]+)$", "", name)
    return _BY_APP.get(name, "")
