"""Validate the Python files emitted by grcc for embedded blocks."""

import re

from gnu_radio_flowgraph_ir.embedded import EPB_ID
from gnu_radio_grc.templates import semantic_grc
from gnu_radio_validation import file_digest


MODULE_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\.py\Z")


def embedded_blocks(grc):
    return [block for block in semantic_grc(grc)["blocks"] if block["id"] == EPB_ID]


def python_modules(grc, entry):
    manifest = {}
    for block in embedded_blocks(grc):
        name = f"{entry.stem}_{block['name']}.py"
        path = module_path(entry, name)
        source = block["parameters"]["_source_code"].encode("utf-8")
        if path.read_bytes() != source:
            raise ValueError(f"compiled EPB differs from the GRC source: {name}")
        manifest[name] = file_digest(path)
    return manifest


def module_path(entry, name):
    if not MODULE_NAME.fullmatch(name) or name == entry.name:
        raise ValueError(f"invalid compiled EPB filename: {name}")
    path = entry.parent / name
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"compiled EPB is missing or is a symlink: {name}")
    return path


def compile_outputs(grc, entry, result):
    if result["exit_code"] != 0 or result["timed_out"] or entry.is_symlink() or not entry.is_file():
        return None
    try:
        modules = python_modules(grc, entry)
        if modules:
            compile(entry.read_bytes(), str(entry), "exec")
        return modules
    except (OSError, ValueError, SyntaxError) as error:
        result["stderr"] = (result["stderr"] + "\n" + str(error)).strip()
        return None
