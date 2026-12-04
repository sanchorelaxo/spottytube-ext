#!/usr/bin/env python3
"""Which SD card a sample goes to, and the panel's list of cards to choose from.

A card is the Spotykach's when it has an SK folder at the top. With one such
card in a reader, that card is used, as before. With several, the one chosen
in the panel (the ``card_root`` setting) is used, and none is used until one
is chosen: a sample written to the wrong card is worse than a question. With
none, a folder chosen in the panel (``card_folder``) stands in for the card.

The tool and the bridge both decide through :func:`pick`, so the panel's
"in use" mark and the card a build writes to cannot disagree.

Stdlib only (tests/test_stdlib_only.py).
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import settings
import volumes

SK = "SK"


def same(a, b):
    """True when two paths name the same folder (``E:\\`` and ``e:/`` do)."""
    def norm(path):
        return os.path.normcase(os.path.normpath(str(path)))
    return norm(a) == norm(b)


def has_sk(root):
    """True when ``root`` holds an SK folder; False when it can't be read."""
    try:
        return (Path(root) / SK).is_dir()
    except OSError:          # a system FAT mount such as /recovery
        return False


def chosen(cfg=None):
    """The card chosen in the panel, or ``""``."""
    cfg = settings.load() if cfg is None else cfg
    return (cfg.get("card_root") or "").strip()


def folder(cfg=None):
    """The folder chosen to stand in for the card, or ``""``."""
    cfg = settings.load() if cfg is None else cfg
    return (cfg.get("card_folder") or "").strip()


def pick(roots=None, choice=None, fallback=None):
    """The card to write to, or None.

    The chosen card when it is in a reader; else the only card with an SK
    folder; else, with no such card in, the chosen folder while its SK folder
    is there; else None, also when several cards have one and none is chosen.
    """
    roots = volumes.fat_roots() if roots is None else roots
    choice = chosen() if choice is None else choice
    found = [Path(root) for root in roots if has_sk(root)]
    if choice:
        for root in found:
            if same(root, choice):
                return root
    if found:
        return found[0] if len(found) == 1 else None
    fallback = folder() if fallback is None else fallback
    return Path(fallback) if fallback and has_sk(fallback) else None


def several(roots=None, choice=None):
    """The SK cards when more than one is in and none is chosen, else []."""
    roots = volumes.fat_roots() if roots is None else roots
    found = [Path(root) for root in roots if has_sk(root)]
    if len(found) < 2 or pick(roots, choice) is not None:
        return []
    return found


def describe(root, using=None):
    """One row of the panel's card list."""
    root = Path(root)
    free, writable = volumes.space(root)
    try:
        size = shutil.disk_usage(root).total
    except OSError:
        size = 0
    return {
        "root": str(root),
        "label": volumes.label(root),
        "size_bytes": size,
        "free_bytes": free,
        "sk": has_sk(root),
        "writable": writable,
        "in_use": using is not None and same(root, using),
    }


def describe_folder(path, using=None):
    """The chosen folder's row: missing when its drive is gone."""
    return {"root": str(path), "found": has_sk(path),
            "in_use": using is not None and same(path, using)}


def listing(roots=None, choice=None, fallback=None):
    """Every card the panel can offer, and the one a sample goes to now.

    Linux lists every FAT mount, the EFI system partition included, so a
    volume with no SK folder that this user can't write to is left out:
    there is nothing to offer for it. Windows lists removable drives only,
    so there a locked card shows up, marked read-only.
    """
    roots = volumes.fat_roots() if roots is None else [Path(r) for r in roots]
    choice = chosen() if choice is None else choice
    fallback = folder() if fallback is None else fallback
    using = pick(roots, choice, fallback)
    cards = []
    for root in roots:
        card = describe(root, using)
        if not card["sk"] and not card["writable"] and os.name != "nt":
            continue
        cards.append(card)
    return {"cards": cards,
            "using": str(using) if using is not None else None,
            "chosen": choice or None,
            "folder": describe_folder(fallback, using) if fallback else None}


def match(root, roots=None):
    """The listed card ``root`` names, or None.

    The bridge acts only on a card it found itself, so a request can't name
    an arbitrary folder to write into.
    """
    roots = volumes.fat_roots() if roots is None else roots
    for candidate in roots:
        if same(candidate, root):
            return Path(candidate)
    return None


def remember(root, path=None, key="card_root"):
    """Store ``root`` as the chosen card (or ``card_folder``) in the settings."""
    merged, errors = settings.validate({key: str(root)},
                                       base=settings.load(path))
    if errors:
        raise ValueError("; ".join(errors))
    settings.save(merged, path)


def set_up(root):
    """Make ``root`` a Spotykach card: create its SK folder.

    The tape folders inside are created by the first sample written to each,
    as on a card the Spotykach set up itself.
    """
    sk = Path(root) / SK
    sk.mkdir(exist_ok=True)
    return sk


def use_folder(chosen_path, path=None):
    """Make the folder picked in the dialog stand in for the card.

    Its SK folder is created when missing. A pick of an SK folder itself
    means the folder around it: SK/SK would never be read.
    """
    root = Path(chosen_path)
    if root.name.upper() == SK and not has_sk(root):
        root = root.parent
    if not root.is_dir():
        raise ValueError(f"{root} is not a folder")
    set_up(root)
    remember(root, path, key="card_folder")
    return root


def forget_folder(path=None):
    """Stop using the chosen folder."""
    remember("", path, key="card_folder")
