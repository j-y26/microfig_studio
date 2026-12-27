"""Recognise files from one shot, such as separate channels and their merge, and share their settings."""

import re
from dataclasses import fields, replace
from os.path import commonprefix

from .calibration import convert_length
from .matching import differences, fingerprint
from .rendering import LENGTHS, Style

_SEPARATORS = "_ -"  # The dash stays last for use in a pattern
# A last part such as 001, 1024 or 20x names another field or objective, not a channel.
_NUMBER = re.compile(r"\d+(\.\d+)?x?", re.I)
_OWN = ("color", "background")  # Contrast depends on each image
_PLAIN = tuple(f.name for f in fields(Style) if f.name not in ("sizing", *LENGTHS, *_OWN))


def split(stem):
    """Separate the last word of a file name from the start it may share with other channels."""
    cut = max(stem.rfind(s) for s in _SEPARATORS)
    head, last = stem[:max(cut, 0)].rstrip(_SEPARATORS), stem[cut + 1:]
    return (head, last) if head and last and not _NUMBER.fullmatch(last) else (stem, "")


def group(infos):
    """Return groups of two or more files. Any recorded difference keeps files apart."""
    found = {}
    for info in infos:
        # Evidence in only some of the files cannot confirm that they belong together.
        key = (info.path.parent, split(info.path.stem)[0].casefold(), info.width, info.height,
               fingerprint(info).sampling is None)
        groups = found.setdefault(key, [])
        for members in groups:
            if not any(differences(m, info) for m in members):
                members.append(info)
                break
        else:
            groups.append([info])
    return [tuple(g) for groups in found.values() for g in groups if len(g) > 1]


def shot_name(stems):
    heads = [split(s)[0] for s in stems]
    if len({h.casefold() for h in heads}) == 1:
        return heads[0]
    # Grouped by hand. Use whole words that all names start with.
    words = [re.split(f"[{_SEPARATORS}]", s) for s in stems]
    shared = commonprefix([[w.casefold() for w in ws] for ws in words])
    return stems[0][:len(" ".join(words[0][:len(shared)]))] or stems[0]


def member_name(stem, name):
    head, last = split(stem)
    return last if last and head.casefold() == name.casefold() else stem


# Edits are compared and copied in parts, so a member can differ in one and still share the others.

def size_key(edits):
    """The entered pixel size in µm, whatever unit or text it was typed with. None if empty."""
    def value(text):
        try:
            return float(f"{convert_length(float(text), edits.pixel_unit.removesuffix('/px')):.6g}")
        except ValueError:
            return text
    if not (edits.x or edits.y):
        return None
    return edits.profile, value(edits.x), value(edits.y) if edits.split else ""


def length_key(edits):
    return (edits.length, edits.unit) if edits.length.strip() else None


def copy_size(source, target, info):
    """Give the target the source's pixel size. The target's own file may still ask for confirmation."""
    candidate = replace(source.candidate, image=info) if source.candidate else None
    if candidate and not source.profile:
        # A measurement copied from another image is not local OME evidence.
        candidate = replace(candidate, source="Shared calibration")
    return replace(target, profile=source.profile, candidate=candidate, pending=True,
                   x=source.x, y=source.y, split=source.split, pixel_unit=source.pixel_unit)


def links(source, target, source_info, target_info):
    """Name what two images have in common now, and so keep in common."""
    a, b = source.style, target.style
    found = {n for n in _PLAIN + LENGTHS if getattr(a, n) == getattr(b, n)}
    if a.sizing == b.sizing and found.issuperset(LENGTHS):
        found.add("sizing")
    if length_key(source) == length_key(target):
        found.add("length")
    if size_key(source) == size_key(target) and not differences(source_info, target_info):
        found.add("size")
    return frozenset(found)


def follow(source, target, linked, info):
    """Return the target's settings after the source changed. Unlinked parts keep their values."""
    a, b = source.style, target.style
    names = [n for n in _PLAIN if n in linked]
    # The numbers only mean something in one unit, so they change unit together or not at all.
    if "sizing" in linked:
        names += ["sizing", *LENGTHS]
    elif a.sizing == b.sizing:
        names += [n for n in LENGTHS if n in linked]
    target = replace(target, style=replace(b, **{n: getattr(a, n) for n in names}))
    if "length" in linked and length_key(source) != length_key(target):
        target = replace(target, length=source.length, unit=source.unit)
    if "size" in linked and size_key(source) != size_key(target):
        target = copy_size(source, target, info)
    return target
