# NGX memory retention during NvVFX playback

On the tested Linux runtime, each VSR initialization created two NGX
memfds. Their original file descriptors and ELF mappings survived effect
teardown. This report records the investigation completed on 2026-12-08.

## Test environment

| Component | Tested version or configuration |
| --- | --- |
| mpv source | 0.42.0, branch `nvvfx-v0.42.0`, investigation base `325f820af5de142685acab906c65f563fe397415` |
| Production binary | `mpv v0.42.0-1-ga05b00f59-dirty` |
| Experimental and instrumented binaries | `mpv v0.42.0-2-g325f820af-dirty` |
| Platform | Debian Forky amd64, NVIDIA GeForce RTX 4070, driver 595.112.13 |
| CUDA tooling | 13.2 for the build and NVRTC |
| NVIDIA VFX | SDK 1.3.0.0, [Linux wheel 0.2.0.0](https://pypi.nvidia.com/nvidia-vfx/) |
| NGX backends | VSR 1.8.3, TrueHDR 1.2.3 |
| Workload | `mpv-random-ai`, random selection from the operator's regular video collection, NVDEC and gpu-next CUDA/Vulkan interop |

Between the two recorded commits, the committed diff changes the LuaJIT build
configuration. The `-dirty` version strings leave the exact working-tree
contents of the binaries unspecified. The external trace used the production
binary from the baselines and reproduced the instrumented build's NGX series.
The SHA256 of the production binary is
`ea98b7b55487428eca329e28e977e45ef9b32048bc52f68fde0a1dcb58cf9c98`.

The [measurement script](nvvfx-ngx-memory-retention/mpv-memory-test-20261208.py)
adds IPC to a temporary copy of the launcher. It samples the first video and
each new video after at least three seconds of playback. The launcher retains
its regular selection and filter logic. The existing VSR filter used
`ultra` quality. In the combined test, TrueHDR followed VSR.

## Initial observation and baselines

Process memory rose on successive video changes. Reading
`/proc/<pid>/smaps` showed that most of the sustained growth came from
mappings named for the two NGX backends. The script counts distinct
`(device, inode)` pairs for NGX memfds. A single inode can back several
mappings. Both backend names appear even with VSR as the only active effect.

| Metric | VSR, 100 switches | VSR + TrueHDR, 100 switches |
| --- | --- | --- |
| Host RSS | 603.92 → 2,354.96 MiB (+1,751.04) | 850.46 → 2,848.26 MiB (+1,997.80) |
| Host PSS | 428.37 → 2,179.42 MiB (+1,751.05) | 672.38 → 2,671.43 MiB (+1,999.05) |
| NGX PSS | 14.05 → 1,419.52 MiB (+1,405.47) | 16.09 → 1,625.07 MiB (+1,608.98) |
| NGX PSS per switch | 14.0547 MiB | 16.0898 MiB (mean of rounded endpoint measurements) |
| NGX inodes | 2 → 202 (+200) | 2 → 202 (+200) |
| Reported process compute memory | 1,297 → 1,298 MiB (range 950–1,298) | 1,241 → 1,588 MiB (range 1,196–1,651) |

Both runs added exactly two NGX inodes at every observed switch, one for each
backend. Neither run showed a plateau. The source CSVs have two decimal
places for memory in MiB. RSS counts resident pages in the
process. PSS apportions shared pages across processes. The NGX columns
restrict those measures to the named memfd mappings. NGX RSS and PSS matched
at the recorded precision. The `nvidia-smi` compute-app values cover reported
compute allocations for mpv. The per-GPU total in the CSV covers the device
across clients. Neither GPU measurement describes host memory.
[VSR baseline](nvvfx-ngx-memory-retention/measurements/baseline-vsr.csv)
· [Combined baseline](nvvfx-ngx-memory-retention/measurements/baseline-vsr-truehdr.csv)

## Process-wide runtime experiment

The process-wide loader in vsr-player 0.8.2 prompted an experiment that kept
the filter's VFX library handles open across filter teardown. Effect creation
and destruction continued at their existing boundaries. The experimental
build and the first 24 switches of the production VSR baseline gave the same
NGX result at every sample. NGX PSS rose from 14.05 to 351.37 MiB
(+337.32 MiB) and inode count rose from 2 to 50. The random selections and
total process memory differed between runs.

The experiment was reverted. Keeping the VFX handles open did not change
the growth in either NGX metric. The comparison covers VSR alone.
[Experimental run](nvvfx-ngx-memory-retention/measurements/runtime-pinned-vsr.csv)

## Instrumented VFX and CUDA lifecycle

A diagnostic build captured NGX `smaps` totals and per-inode values around
VFX and CUDA calls for the first video and three switches. The
[diagnostic patch](nvvfx-ngx-memory-retention/instrumented-diagnosis.patch)
is an archived experiment. The opt-in `MPV_NVVFX_TRACE_NGX=1` enabled the
snapshots.

| Call or phase | Observed NGX change |
| --- | --- |
| `NvVFX_CreateEffect()` | Count and PSS stayed the same across each call. |
| `NvVFX_Load()` | Two new inodes per call, adding 11,960 KiB PSS. VSR accounted for 11,252 KiB and TrueHDR for 708 KiB. |
| First `NvVFX_Run()` | The existing VSR mapping gained 2,432 KiB PSS, reaching 13,684 KiB. TrueHDR stayed at 708 KiB. Each pair then accounted for 14,392 KiB (14.0546875 MiB). |
| `NvVFX_DestroyEffect()` and image deallocation | All previously observed NGX inodes and their PSS survived each teardown. |
| CUDA stream and event teardown, VFX library unload | The same inodes and PSS persisted. |
| Final `cuCtxDestroy()` | CUDA reported success. All eight inodes and their 57,568 KiB PSS persisted immediately after return. |

The `status=0` on a diagnostic snapshot of `NvVFX_DestroyEffect()` is a
placeholder for a void function. `NvVFX_Load()` is the observed allocation
trigger. The snapshots locate the persistent resources across teardown
boundaries without exposing the internal release decisions.
[Call snapshots](nvvfx-ngx-memory-retention/measurements/instrumented-vsr-calls.csv)

## NVIDIA-internal shutdown path

Static inspection of `libnvngxruntime.so` (ELF build ID
`4bc88b595034bc54f1661521dea0f44552104f9f`) found that effect
initialization acquires a runtime manager for its CUDA context. The
`NvNGXFeatureHelper` destructor has a shutdown path that releases the
manager if acquisition succeeded. `NvNGXRuntimeManager::Release()` can
call `ShutdownNGX()` when its reference count reaches zero.
`ShutdownNGX()` can destroy the NGX parameters and dispatch to
`NVSDK_NGX_CUDA_Shutdown()` or `NVSDK_NGX_CUDA_Shutdown1()`. The
manager does not propagate the native shutdown result to the VFX caller.

The driver library `libnvidia-ngx.so.595.112.13` (ELF build ID
`0057652394b6160eb42bcbb934709b13fe1a3fee`) has a native path that
creates memfds and loads them through `/proc/self/fd/`. A separate helper
at ELF virtual address `0xd2b90` can close the saved descriptor, call
`dlclose()` on the saved loader handle and free their container.
These are static code paths. The actual calls, reference-count
transitions and return status of the internal NGX shutdown remain
unverified. In particular, the exact reason that the observed objects
escape this cleanup is unresolved.

## External trace of the production binary

The external syscall and loader traces covered the first video and three
switches with VSR alone. The production binary reached the same NGX inode counts
(2, 4, 6, 8) and NGX PSS (14.05, 28.11, 42.16, 56.22 MiB) as the
instrumented build. Total PSS grew by 59.37 MiB in the external run.
Reported process compute memory remained at 1,297 MiB.
[External measurements](nvvfx-ngx-memory-retention/measurements/external-trace-vsr.csv)
· [Instrumented measurements](nvvfx-ngx-memory-retention/measurements/instrumented-vsr.csv)

For each backend in each cycle, `memfd_create()` returned an original FD.
`dup()` produced a temporary FD which was closed successfully. The loader
then opened `/proc/self/fd/<original-fd>` on behalf of
`libnvidia-ngx.so.1`, using the now-available temporary FD number for two
file-backed `mmap()` calls followed by another successful `close()`.
The syscall filter omitted `openat()`. The loader path and the renewed
use of the FD identify the reopening.

| Cycle | TrueHDR original / temporary FD | VSR original / temporary FD |
| --- | --- | --- |
| First video | 147 / 148 | 148 / 149 |
| Switch 1 | 173 / 174 | 174 / 175 |
| Switch 2 | 177 / 178 | 178 / 179 |
| Switch 3 | 181 / 182 | 182 / 183 |

The eight original descriptors have no corresponding close in the mpv
trace. The recorded range closes that covered these numbers occurred in
separate `nvidia-smi` processes. Closing the temporary FDs leaves the
`mmap()` regions valid. The nearby `munmap()` calls trim the loader's
address-space reservation and release a temporary 59,113,472-byte
anonymous VSR allocation. After setup, the full syscall capture shows no
successful unmap, remap or fixed mapping over the loaded NGX ranges.
[Syscall excerpt](nvvfx-ngx-memory-retention/traces/syscall-excerpt.txt)
· [Linux mmap(2)](https://man7.org/linux/man-pages/man2/mmap.2.html)

During ordinary teardown the loader reports `calling fini` and
`destroying link map` for the on-disk VSR library and VFX objects that
unload. The eight `/proc/self/fd/…` objects reach `calling fini` only
in the exit sequence. Their link maps have no destruction event. Kernel
process teardown releases the remaining mappings and descriptors.
[Loader excerpt](nvvfx-ngx-memory-retention/traces/loader-excerpt.txt)

The virtual ELF spans in the loader trace are 61,288,928 bytes for VSR
and 6,020,384 bytes for TrueHDR. Their address space includes portions
with little or no resident memory. The original trace did not record the
file lengths of these memfds. The on-disk library lengths, transient
anonymous allocation and resident PSS describe different resources.

## Independent reproduction

ComfyUI Nvidia VFX Nodes issue 57 reproduces the growth in a standalone
`VideoSuperRes` loop on Linux with an RTX 3090 and NVIDIA driver
610.57.04. With wheel 0.2.0.0, each load and destruction left two more open
memfd descriptors with the same backend names. The report saw one per load
in 0.1.0.1. It reports approximate memfd sizes of 56 MB and 3 MB for
0.2.0.0. Here the 14.0547 MiB per VSR initialization measures resident PSS.
[ComfyUI Nvidia VFX Nodes issue 57](https://github.com/Comfy-Org/ComfyUI_Nvidia_VFX_Nodes/issues/57)

## Conclusion

The observed mpv VSR path synchronizes its CUDA stream and destroys the
effect with the documented `NvVFX_DestroyEffect()` before releasing its
own image buffers, CUDA resources and library handles. The investigation
found no misuse of the public VFX API. The retained original descriptors
and ELF mappings belong to the NVIDIA runtime. The public VFX interface
provides no supported way for the filter to request their release beyond its
existing effect teardown. The NGX SDK shutdown documented for direct NGX
clients operates on an SDK instance those clients own.
[Filter and effect teardown in the mpv integration patch](../patches/mpv/0001-add-nvvfx-vsr-and-truehdr.patch)
· [VFX API reference](https://docs.nvidia.com/maxine/vfx/latest/API/Reference/VideoEffectsFunctions.html#nvvfx-destroyeffect)
· [NGX programming guide](https://docs.nvidia.com/ngx/programming-guide/index.html#shutdown)

Reusing a loaded effect can reduce new initializations and slow or avoid
the accumulation during reuse. It leaves the underlying release behavior
unresolved. The investigation is closed for this runtime. Further
attribution requires visibility into NVIDIA's shutdown and ownership
state. No filter architecture change was planned as part of this investigation.

## Archived evidence

The artifacts in [`nvvfx-ngx-memory-retention/`](nvvfx-ngx-memory-retention/)
contain the original measurement script by content, the recorded CSVs
without the video path column, the instrumentation patch and short trace
excerpts. Video paths, absolute local paths and raw diagnostic inode
identifiers are omitted from the archived data. Run versions and sample
counts are recorded above. The excerpts retain original line numbers and
SHA256 hashes of the corresponding raw trace streams. The retention checks
used the complete raw streams.

| Artifact | Experiment |
| --- | --- |
| `measurements/baseline-vsr.csv`, `measurements/baseline-vsr-truehdr.csv` | Production runs, 101 samples each |
| `measurements/runtime-pinned-vsr.csv` | Process-wide library lifetime, 25 samples |
| `measurements/instrumented-vsr.csv`, `measurements/instrumented-vsr-calls.csv` | Diagnostic build, four playback samples and selected before/after call snapshots |
| `measurements/external-trace-vsr.csv`, `traces/syscall-excerpt.txt`, `traces/loader-excerpt.txt` | Unmodified production build, four playback samples and both traces |
| `instrumented-diagnosis.patch` | Diagnostic instrumentation against the investigation base |

The archived patch normalizes whitespace in blank context lines and trims
the final blank context line. The source changes still apply to the
investigation base. The original patch SHA256 is
`ace911c38a6f7986e155856ae2914bf9309dbcf8779590614507389321845797`.
Verify the archived files from the repository root.

```sh
(cd DOCS/nvvfx-ngx-memory-retention && sha256sum -c SHA256SUMS)
```

## Regression test for a new runtime

Use the existing launcher with the mpv binary and NVIDIA runtime being
qualified. Record the reported mpv version, driver, wheel and NGX backend
versions. Run the existing measurement in both modes from the repository
root. Use `--launcher /path/to/mpv-random-ai` if it is installed outside
the script's default location.

```sh
python3 DOCS/nvvfx-ngx-memory-retention/mpv-memory-test-20261208.py
python3 DOCS/nvvfx-ngx-memory-retention/mpv-memory-test-20261208.py --rtx-hdr
```

Keep the random selection, three-second sampling interval and 100
switches for the full comparison. `--count 3` is enough for an initial check
of the old signature. The script prints the result directory and mpv PID.
It measures mappings via `smaps`. To observe descriptors as well, use the
reported PID as `mpv_pid` in a separate shell during playback.

```sh
ls -l "/proc/$mpv_pid/fd" | rg 'memfd:.*libnvidia-ngx'
```

Sample FDs after initialization, when loader temporaries have closed, and
compare across repeated loads. A syscall trace can distinguish originals
from short-lived duplicates and confirm release at teardown. Verify from
the filter logs that both intended modes initialize and play. A passing
result shows no sustained linear growth in NGX inodes, retained original
memfd FDs or NGX PSS across repeated effect initialization. Confirm any
apparent plateau over the full 100 switches and retain host RSS/PSS and
reported compute memory as secondary observations.
