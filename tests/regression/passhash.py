# 透传 stdin→stdout，同时记每帧 md5（帧大小 = W*H*6，rgb48）
import sys, hashlib
w, h = map(int, sys.argv[1].split('x')); n = w * h * 6; out = open(sys.argv[2], 'w')
i, inp, o = 0, sys.stdin.buffer, sys.stdout.buffer
while True:
    b = inp.read(n)
    if not b: break
    o.write(b)
    if len(b) == n: out.write(f'{i} {hashlib.md5(b).hexdigest()}\n'); i += 1
    else: out.write(f'partial {len(b)}\n')
o.flush(); out.close()
