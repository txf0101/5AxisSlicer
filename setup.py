from __future__ import annotations

import os
import sys
from pathlib import Path

from setuptools import setup


def native_build() -> tuple[list[object], dict[str, object]]:
    """Return native build hooks only when the caller explicitly opts in."""
    if os.environ.get("FIVE_AXIS_BUILD_NATIVE") != "1":
        return [], {}

    from pybind11.setup_helpers import Pybind11Extension, build_ext

    extra_compile_args: list[str]
    extra_link_args: list[str] = []
    if os.name == "nt":
        extra_compile_args = ["/O2", "/W4", "/utf-8", "/fp:precise", "/openmp"]
    elif sys.platform == "darwin":
        extra_compile_args = ["-O3", "-Wall", "-Wextra", "-Wpedantic"]
    else:
        extra_compile_args = ["-O3", "-Wall", "-Wextra", "-Wpedantic", "-fopenmp"]
        extra_link_args = ["-fopenmp"]
    extension = Pybind11Extension(
        "five_axis_slicer_native",
        [str(Path("native") / "five_axis_slicer_native.cpp")],
        cxx_std=17,
        extra_compile_args=extra_compile_args,
        extra_link_args=extra_link_args,
    )
    return [extension], {"build_ext": build_ext}


extensions, commands = native_build()
setup(
    ext_modules=extensions,
    cmdclass=commands,
)
