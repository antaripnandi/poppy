"""Windows Voice Capture DSP in source mode, using the default audio endpoints."""

from contextlib import ExitStack
import ctypes as ct
from ctypes import wintypes as wt
from uuid import UUID

from poppy.core.dictation_windows import _Variant, _WaveFormat, _uia_method, _uia_object
from poppy.core.system_controls import GUID
from poppy.core.system_features import _windows_com_interface


def _guid(value):
    return GUID.from_buffer_copy(UUID(value).bytes_le)


class _PropertyKey(ct.Structure):
    _fields_ = [("format", GUID), ("property", wt.DWORD)]


class _MediaType(ct.Structure):
    _fields_ = [("major", GUID), ("subtype", GUID), ("fixed_size", wt.BOOL),
                ("temporal", wt.BOOL), ("sample_size", wt.ULONG), ("format", GUID),
                ("unknown", ct.c_void_p), ("size", wt.ULONG), ("bytes", ct.c_void_p)]


class _Output(ct.Structure):
    _fields_ = [("buffer", ct.c_void_p), ("status", wt.DWORD), ("timestamp", ct.c_int64), ("duration", ct.c_int64)]


def _check(result):
    if result < 0:
        raise OSError(f"Windows echo capture error {result & 0xffffffff:08X}")


class EchoMicrophone:
    def __init__(self):
        self._resources = ExitStack()
        try:
            self._initialize()
        except BaseException:
            self.close()
            raise

    def _initialize(self):
        stack = self._resources
        self._dmo, _ = stack.enter_context(_windows_com_interface(
            "745057c7-f353-4f2d-a7ee-58434477730e", "d8ad0f58-5494-4102-97c5-ec798e59bcf4"))
        iid = _guid("886d8eeb-8cf2-4446-8d02-cdba1dbdcf99")
        with _uia_object(self._dmo, 0, (ct.POINTER(GUID), ct.byref(iid))) as properties:
            if not properties:
                raise OSError("Windows echo capture settings are unavailable.")
            group = _guid("6f52c567-0360-4bd2-9617-ccbf1421c939")
            set_value = _uia_method(properties, 6, ct.POINTER(_PropertyKey), ct.POINTER(_Variant))
            for index, variant_type, value in ((2, 3, 0), (3, 11, 0xffff), (4, 3, 0xffffffff)):
                # AEC mode, source mode, and default render/capture endpoints.
                setting = _Variant(type=variant_type)
                setting.data[0] = value
                _check(set_value(properties, ct.byref(_PropertyKey(group, index)), ct.byref(setting)))

        fmt = _WaveFormat(1, 1, 16000, 32000, 2, 16, 0)
        pcm = _guid("00000001-0000-0010-8000-00aa00389b71")
        media_type = _MediaType(_guid("73647561-0000-0010-8000-00aa00389b71"), pcm, 1, 0, 0,
                                _guid("05589f81-c356-11ce-bf01-00aa0055595a"), None,
                                ct.sizeof(fmt), ct.addressof(fmt))
        _check(_uia_method(self._dmo, 9, wt.DWORD, ct.POINTER(_MediaType), wt.DWORD)(
            self._dmo, 0, ct.byref(media_type), 0))
        _check(_uia_method(self._dmo, 18)(self._dmo))
        stack.callback(_uia_method(self._dmo, 19), self._dmo)  # FreeStreamingResources

        mf = ct.WinDLL("mfplat", winmode=0x00000800)
        mf.MFStartup.argtypes = (wt.ULONG, wt.DWORD)
        mf.MFCreateMemoryBuffer.argtypes = (wt.DWORD, ct.POINTER(ct.c_void_p))
        mf.MFCreateLegacyMediaBufferOnMFMediaBuffer.argtypes = (ct.c_void_p, ct.c_void_p, wt.DWORD,
                                                                ct.POINTER(ct.c_void_p))
        _check(mf.MFStartup(0x00020070, 1))
        stack.callback(mf.MFShutdown)
        memory, self._buffer = ct.c_void_p(), ct.c_void_p()
        _check(mf.MFCreateMemoryBuffer(6400, ct.byref(memory)))
        stack.callback(_uia_method(memory, 2), memory)
        _check(mf.MFCreateLegacyMediaBufferOnMFMediaBuffer(None, memory, 0, ct.byref(self._buffer)))
        stack.callback(_uia_method(self._buffer, 2), self._buffer)
        self._process = _uia_method(self._dmo, 22, wt.DWORD, wt.DWORD, ct.POINTER(_Output), ct.POINTER(wt.DWORD))

    def read(self):
        chunks = []
        set_len = _uia_method(self._buffer, 3, wt.DWORD)
        get_ptr = _uia_method(self._buffer, 5, ct.POINTER(ct.c_void_p), ct.POINTER(wt.DWORD))
        for _ in range(8):
            _check(set_len(self._buffer, 0))
            output, status = _Output(self._buffer), wt.DWORD()
            _check(self._process(self._dmo, 0, 1, ct.byref(output), ct.byref(status)))
            pointer, length = ct.c_void_p(), wt.DWORD()
            _check(get_ptr(self._buffer, ct.byref(pointer), ct.byref(length)))
            if pointer and length.value:
                chunks.append(ct.string_at(pointer, min(6400, length.value) & ~1))
            if not (output.status & 0x01000000):
                break
        return b"".join(chunks)

    def close(self):
        self._resources.close()
