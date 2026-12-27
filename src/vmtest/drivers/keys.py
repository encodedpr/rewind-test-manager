"""Key-name abstraction — two encoders, one canonical name set.

Canonical names are AHK-style and case-insensitive: "ENTER", "ESC", "DOWN",
"F5", "CTRL", "a", "3"...

- scancodes()     -> PS/2 set-1 make/break codes for VBox `keyboardputscancode`
- qemu_key()      -> QEMU `sendkey` key names
"""

# PS/2 scan code set 1 (what VirtualBox's keyboardputscancode expects).
# Extended keys use the 0xE0 prefix; break = make | 0x80 on the last byte.
_SET1 = {
    "ESC": (0x01,),
    "BACKSPACE": (0x0E,),
    "TAB": (0x0F,),
    "ENTER": (0x1C,),
    "KPENTER": (0xE0, 0x1C),
    "CTRL": (0x1D,),
    "CTRLR": (0xE0, 0x1D),
    "SHIFT": (0x2A,),
    "LSHIFT": (0x2A,),
    "SHIFTR": (0x36,),
    "ALT": (0x38,),
    "ALTR": (0xE0, 0x38),
    "SPACE": (0x39,),
    "CAPSLOCK": (0x3A,),
    "MINUS": (0x0C,),
    "EQUAL": (0x0D,),
    "LBRACKET": (0x1A,),
    "RBRACKET": (0x1B,),
    "BACKSLASH": (0x2B,),
    "SEMICOLON": (0x27,),
    "QUOTE": (0x28,),
    "BACKTICK": (0x29,),
    "COMMA": (0x33,),
    "PERIOD": (0x34,),
    "SLASH": (0x35,),
    "UP": (0xE0, 0x48),
    "DOWN": (0xE0, 0x50),
    "LEFT": (0xE0, 0x4B),
    "RIGHT": (0xE0, 0x4D),
    "HOME": (0xE0, 0x47),
    "END": (0xE0, 0x4F),
    "PAGEUP": (0xE0, 0x49),
    "PAGEDOWN": (0xE0, 0x51),
    "INSERT": (0xE0, 0x52),
    "DELETE": (0xE0, 0x53),
    "WINL": (0xE0, 0x5B),
    "WINR": (0xE0, 0x5C),
    "MENU": (0xE0, 0x5D),
    "PRINTSCREEN": (0xE0, 0x37),
    **{f"F{i}": (0x3A + i,) for i in range(1, 11)},  # F1..F10 = 0x3B..0x44
    "F11": (0x57,),
    "F12": (0x58,),
}

_LETTERS = {
    "A": 0x1E, "B": 0x30, "C": 0x2E, "D": 0x20, "E": 0x12, "F": 0x21,
    "G": 0x22, "H": 0x23, "I": 0x17, "J": 0x24, "K": 0x25, "L": 0x26,
    "M": 0x32, "N": 0x31, "O": 0x18, "P": 0x19, "Q": 0x10, "R": 0x13,
    "S": 0x1F, "T": 0x14, "U": 0x16, "V": 0x2F, "W": 0x11, "X": 0x2D,
    "Y": 0x15, "Z": 0x2C,
}

_DIGITS = {
    "1": 0x02, "2": 0x03, "3": 0x04, "4": 0x05, "5": 0x06,
    "6": 0x07, "7": 0x08, "8": 0x09, "9": 0x0A, "0": 0x0B,
}

# QEMU `sendkey` key names (human-monitor-command / QMP input-send-event).
_QEMU = {
    "ESC": "esc",
    "BACKSPACE": "backspace",
    "TAB": "tab",
    "ENTER": "ret",
    "KPENTER": "kp_enter",
    "CTRL": "ctrl",
    "CTRLR": "ctrl-r",
    "SHIFT": "shift",
    "LSHIFT": "shift",
    "SHIFTR": "shift-r",
    "ALT": "alt",
    "ALTR": "alt-r",
    "SPACE": "spc",
    "CAPSLOCK": "caps_lock",
    "MINUS": "minus",
    "EQUAL": "equal",
    "LBRACKET": "bracket_left",
    "RBRACKET": "bracket_right",
    "BACKSLASH": "backslash",
    "SEMICOLON": "semicolon",
    "QUOTE": "apostrophe",
    "BACKTICK": "grave",
    "COMMA": "comma",
    "PERIOD": "dot",
    "SLASH": "slash",
    "UP": "up",
    "DOWN": "down",
    "LEFT": "left",
    "RIGHT": "right",
    "HOME": "home",
    "END": "end",
    "PAGEUP": "pgup",
    "PAGEDOWN": "pgdn",
    "INSERT": "ins",
    "DELETE": "del",
    "WINL": "meta_l",
    "WINR": "meta_r",
    "MENU": "menu",
    "PRINTSCREEN": "print",
    **{f"F{i}": f"f{i}" for i in range(1, 13)},
}


def _lookup(name: str) -> tuple:
    key = name.upper()
    if key in _SET1:
        return _SET1[key]
    if len(key) == 1 and key in _LETTERS:
        return (_LETTERS[key],)
    if len(key) == 1 and key in _DIGITS:
        return (_DIGITS[key],)
    raise KeyError(f"unknown key name {name!r}")


_MODS = {"CTRL", "CTRLR", "SHIFT", "LSHIFT", "SHIFTR", "ALT", "ALTR", "WINL", "WINR"}


def _is_mod(name: str) -> bool:
    return name.upper() in _MODS


def chord_groups(keys) -> list[list[str]]:
    """Split a key sequence into chord groups.

    Leading modifiers attach to the next non-modifier key as one chord:
        ["CTRL", "a"]            -> [["CTRL", "a"]]
        ["ALT", "n"]             -> [["ALT", "n"]]
        ["ENTER", "DOWN"]        -> [["ENTER"], ["DOWN"]]
        ["CTRL", "c", "CTRL", "v"] -> [["CTRL", "c"], ["CTRL", "v"]]
        ["CTRL"]                 -> [["CTRL"]]        (lone modifier: tap)
    """
    groups: list[list[str]] = []
    held: list[str] = []
    for name in keys:
        if _is_mod(name):
            held.append(name)
        else:
            groups.append([*held, name])
            held = []
    if held:
        groups.append(held)
    return groups


def scancodes(keys) -> list[str]:
    """Flatten key names into PS/2 set-1 make/break hex codes for VBox.

    Chords emit modifier-make, final-make, final-break, modifier-break —
    exactly what an OS sees when a user holds Alt and presses N.
    """
    out = []
    for group in chord_groups(keys):
        if len(group) == 1 and not _is_mod(group[0]):
            make = _lookup(group[0])
            out.extend(f"{b:02x}" for b in make)
            brk = list(make)
            brk[-1] |= 0x80
            out.extend(f"{b:02x}" for b in brk)
            continue
        if group[-1] and not _is_mod(group[-1]):
            mods, final = group[:-1], group[-1]
            for m in mods:  # hold modifiers
                out.extend(f"{b:02x}" for b in _SET1[m.upper()])
            make = _lookup(final)
            out.extend(f"{b:02x}" for b in make)
            brk = list(make)
            brk[-1] |= 0x80
            out.extend(f"{b:02x}" for b in brk)
            for m in reversed(mods):  # release modifiers
                brk = list(_SET1[m.upper()])
                brk[-1] |= 0x80
                out.extend(f"{b:02x}" for b in brk)
        else:  # only modifiers: tap each
            for m in group:
                make = _SET1[m.upper()]
                out.extend(f"{b:02x}" for b in make)
                brk = list(make)
                brk[-1] |= 0x80
                out.extend(f"{b:02x}" for b in brk)
    return out


def qemu_key(name: str) -> str:
    """Map a canonical key name to a QEMU `sendkey` key name."""
    key = name.upper()
    if key in _QEMU:
        return _QEMU[key]
    if len(key) == 1 and (key.isalpha() or key.isdigit()):
        return key.lower() if key.isalpha() else key
    raise KeyError(f"unknown key name {name!r}")


def qemu_combo(group) -> str:
    """Map a chord group to a QEMU `sendkey` combo: ['ALT','n'] -> 'alt-n'."""
    return "-".join(qemu_key(k) for k in group)
