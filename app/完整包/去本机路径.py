"""独立版 Python 去掉本机路径（分发.sh、完整包.sh 用；12-15）：发出去的包里不能有这台 Mac 的用户名、硬盘名。
- lib/python3.x/_sysconfigdata_*.py：uv 装 Python 时把本机安装位置写进去了（只有编译 C 扩展时才用），换回独立版原来的 /install
- bin/ 下 pip 装的命令行小脚本：第一行写死了打包时的 Python 路径，引擎和环境都用不到，删掉
- lib/libpython3.x.dylib 的身份名：uv 改成了本机绝对路径，换成相对的（python3 程序本身不链接它）
用法：python3 去本机路径.py 独立版Python目录 …"""
import glob, os, re, subprocess, sys

for d in sys.argv[1:]:
    for f in glob.glob(os.path.join(d, 'lib', 'python3.*', '_sysconfigdata_*.py')):
        s = open(f, encoding='utf-8').read()
        m = re.search(r"""["']prefix["']: ["']([^"']+)["']""", s)
        if m and m.group(1) != '/install':
            open(f, 'w', encoding='utf-8').write(s.replace(m.group(1), '/install'))
        for c in glob.glob(os.path.join(os.path.dirname(f), '__pycache__', os.path.basename(f)[:-3] + '.*.pyc')):
            os.remove(c)
    for f in glob.glob(os.path.join(d, 'bin', '*')):
        if os.path.islink(f) or not os.path.isfile(f): continue
        with open(f, 'rb') as fh: head = fh.read(1024)      # 路径带中文、空格时 uv 写成两行的 sh 跳板，路径在第二行
        if head.startswith(b'#!') and (b'/Volumes/' in head or b'/Users/' in head or b'/private/' in head):
            os.remove(f)
    for f in glob.glob(os.path.join(d, 'lib', 'libpython3.*.dylib')):
        if os.path.islink(f): continue
        subprocess.run(['install_name_tool', '-id', '@executable_path/../lib/' + os.path.basename(f), f], check=True, capture_output=True)
        subprocess.run(['codesign', '--force', '-s', '-', f], check=True, capture_output=True)
