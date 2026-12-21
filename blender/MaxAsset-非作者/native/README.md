# MaxAsset native acceleration

This directory contains the small, optional C++ core used for the measured
ProOptimizer mesh-reduction hot path. It does not parse MAX scene data and
does not access Blender data. Python transfers flat geometry/UV/material/
smoothing arrays at this single boundary. Missing or incompatible binaries,
or meshes with unsupported custom data, automatically use Blender Decimate.

The interface is a versioned C ABI loaded with `ctypes`, so it is independent
of Blender's Python minor version. `MAXASSET_DISABLE_NATIVE=1` forces the
fallback for diagnostics and A/B benchmarks.

Windows x64 build (Visual Studio 2022 Build Tools):

```bat
call "%ProgramFiles(x86)%\Microsoft Visual Studio\2022\BuildTools\VC\Auxiliary\Build\vcvars64.bat"
cl /nologo /O2 /GL /LD /std:c++17 /EHsc /GR- /MT /W4 ^
  /I native\third_party\meshoptimizer ^
  native\src\maxasset_native.cpp ^
  native\third_party\meshoptimizer\simplifier.cpp ^
  native\third_party\meshoptimizer\allocator.cpp ^
  /link /LTCG /OUT:native\windows\x64\maxasset_native.dll
```

The simplifier uses the MIT-licensed meshoptimizer project; its pinned source
and license are under `third_party/meshoptimizer`. Until matching Linux and
macOS binaries are packaged, those systems retain the Blender fallback and
full add-on functionality.
