"""Child half: confine this process, then run one recipe from stdin.

Linux only. After confine() the process can compute, allocate, write to pipes it
already holds and exit. Any other system call kills it.
"""
import ctypes
import json
import os
import platform
import resource
import struct
import sys

# read write mmap mprotect munmap brk rt_sigaction rt_sigprocmask rt_sigreturn
# mremap madvise futex exit exit_group clock_gettime getrandom
SYSCALLS = {
    'x86_64': (0xC000003E, (0, 1, 9, 10, 11, 12, 13, 14, 15, 25, 28, 202, 60, 231, 228, 318)),
    'aarch64': (0xC00000B7, (63, 64, 222, 226, 215, 214, 134, 135, 139, 216, 233, 98, 93, 94, 113, 278)),
}
KILL, ALLOW = 0x80000000, 0x7FFF0000


def limit(memory, seconds):
    for kind, value in ((resource.RLIMIT_AS, memory), (resource.RLIMIT_CPU, seconds),
                        (resource.RLIMIT_FSIZE, 0)):
        resource.setrlimit(kind, (value, value))


def confine():
    """Install the filter, or raise. Never continue without it."""
    arch, numbers = SYSCALLS[platform.machine()]
    count = len(numbers)
    program = [(0x20, 0, 0, 4), (0x15, 1, 0, arch), (0x06, 0, 0, KILL), (0x20, 0, 0, 0)]
    program += [(0x15, count - i, 0, number) for i, number in enumerate(numbers)]
    program += [(0x06, 0, 0, KILL), (0x06, 0, 0, ALLOW)]
    code = ctypes.create_string_buffer(b''.join(struct.pack('HBBI', *op) for op in program))

    class Program(ctypes.Structure):
        _fields_ = [('length', ctypes.c_ushort), ('filter', ctypes.c_void_p)]
    libc = ctypes.CDLL(None, use_errno=True)
    unsigned = ctypes.c_ulong
    # A zero core limit does not stop a piped core handler. This does.
    if libc.prctl(4, unsigned(0), unsigned(0), unsigned(0), unsigned(0)):
        raise OSError(ctypes.get_errno(), 'dumpable')
    if libc.prctl(38, unsigned(1), unsigned(0), unsigned(0), unsigned(0)):  # no new privileges
        raise OSError(ctypes.get_errno(), 'no_new_privs')
    if libc.prctl(22, unsigned(2), ctypes.byref(Program(len(program), ctypes.addressof(code)))):
        raise OSError(ctypes.get_errno(), 'seccomp')


def main():
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import sandbox
    request = json.load(sys.stdin)
    builtins = sandbox.preload()
    limit(request['memory'], request['seconds'])
    confine()
    data = sandbox.execute(request, builtins).encode()
    while data:
        data = data[os.write(1, data):]
    os._exit(0)


if __name__ == '__main__':
    main()
