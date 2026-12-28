"""Recognise files from one shot, such as separate channels and their merge, and share their settings."""

import re
from dataclasses import fields, replace
from os.path import commonprefix

from .calibration import Candidate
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

def size_key(entry):
    """Compare full-precision measurements. Display text can be a pending proposal."""
    return (entry.edits.profile, entry.spacing) if entry.spacing and not entry.edits.pending else None


def length_key(edits):
    return (edits.length, edits.unit) if edits.length.strip() else None


def copy_size(source, target, info):
    """Give the target the source's pixel size. The target's own file may still ask for confirmation."""
    if size_key(source) is None:
        return target
    edits = source.edits
    # A manual measurement may have no candidate. Never transfer the source's
    # confirmation or describe another image's measurement as local OME evidence.
    candidate = (replace(edits.candidate, image=info, spacing=source.spacing) if edits.profile
                 else Candidate(info, source.spacing, "Shared calibration"))
    return replace(target, profile=edits.profile, candidate=candidate, pending=True,
                   pixel_unit=edits.pixel_unit)


def links(source, target):
    """Name what two images have in common now, and so keep in common."""
    a, b = source.edits.style, target.edits.style
    found = {n for n in _PLAIN + LENGTHS if getattr(a, n) == getattr(b, n)}
    if a.sizing == b.sizing and found.issuperset(LENGTHS):
        found.add("sizing")
    if length_key(source.edits) == length_key(target.edits):
        found.add("length")
    # Reopening a draft must not link it to a sibling just because the text
    # happens to match. Leave a sibling's own unfinished decision alone.
    if (source.committed_size == target.committed_size and not target.edits.pending
            and size_key(target) == target.committed_size
            and (target.spacing or not (target.edits.x or target.edits.y))
            and not differences(source.info, target.info)):
        found.add("size")
    return frozenset(found)


def follow(source, target, linked):
    """Follow live appearance and length edits independently of calibration."""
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
    return target
