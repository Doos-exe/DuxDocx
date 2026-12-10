"""Apply a memory ceiling inside the disposable PDF worker."""

import sys

MAX_WORKER_MEMORY = 512 * 1024 * 1024
LIMIT_SETUP_FAILED = 3
MEMORY_ERROR = "This PDF exceeded the converter's memory limit. Try splitting it into smaller files."


def limit_worker_memory(max_bytes=MAX_WORKER_MEMORY):
    if sys.platform == "win32":
        _limit_windows_memory(max_bytes)
    elif sys.platform.startswith("linux"):
        import resource

        inherited = resource.getrlimit(resource.RLIMIT_AS)
        limit = min([max_bytes] + [value for value in inherited if value != resource.RLIM_INFINITY])
        resource.setrlimit(resource.RLIMIT_AS, (limit, limit))


def _limit_windows_memory(max_bytes):
    import ctypes
    from ctypes import wintypes

    # These layouts follow winnt.h. SIZE_T and ULONG_PTR follow pointer width.
    class BasicLimits(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_int64),
            ("PerJobUserTimeLimit", ctypes.c_int64),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        ]

    class ExtendedLimits(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", BasicLimits),
            ("IoInfo", ctypes.c_uint64 * 6),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
    kernel.CreateJobObjectW.restype = wintypes.HANDLE
    kernel.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD]
    kernel.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]

    job = kernel.CreateJobObjectW(None, None)
    if not job:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        limits = ExtendedLimits()
        limits.BasicLimitInformation.LimitFlags = 0x100  # JOB_OBJECT_LIMIT_PROCESS_MEMORY
        limits.ProcessMemoryLimit = max_bytes
        info_class = 9  # JobObjectExtendedLimitInformation
        if not kernel.SetInformationJobObject(job, info_class, ctypes.byref(limits), ctypes.sizeof(limits)):
            raise ctypes.WinError(ctypes.get_last_error())
        if not kernel.AssignProcessToJobObject(job, kernel.GetCurrentProcess()):
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        # The assigned worker keeps the job alive until it exits.
        kernel.CloseHandle(job)
