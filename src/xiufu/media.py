"""读素材信息（ffprobe）：音轨、视频流的起点。结果按（路径、大小、修改时间）缓存，文件变了自动重读。

时间约定：ffmpeg 默认把文件起点（format start_time）当 0。原片第 n 帧的时间 = video_start(原片) + n / 帧率，
同一文件里音频的时间也按这个起点算；导出截音频、生成代理、按帧号跳转都用这一条。
"""
import functools, json, os, subprocess


def _key(path):
    st = os.stat(path)
    return os.path.abspath(path), st.st_size, int(st.st_mtime)


@functools.lru_cache(64)
def _info(key):
    out = subprocess.run(['ffprobe', '-v', 'error', '-show_entries',
                          'format=start_time,duration:stream=index,codec_type,codec_name,sample_rate,channels,start_time',
                          '-of', 'json', key[0]], capture_output=True, text=True, check=True).stdout
    return json.loads(out)


def info(path):
    return _info(_key(path))


def _f(v):
    try: return float(v)
    except (TypeError, ValueError): return 0.0


def has_video(path):
    """有没有真正的视频流（封面图那种 attached_pic 不算）。"""
    return any(s.get('codec_type') == 'video' and s.get('codec_name') not in ('mjpeg', 'png', 'bmp') for s in info(path).get('streams', []))


def audio_codec(path):
    return next((s.get('codec_name') or '' for s in info(path).get('streams', []) if s.get('codec_type') == 'audio'), '')


def audio_streams(path):
    """文件里的音轨：[{'序号': 第几条音轨, '采样率', '声道', '起点': 相对文件起点的秒数}]。"""
    j = info(path); fs = _f(j.get('format', {}).get('start_time'))
    out = []
    for s in j.get('streams', []):
        if s.get('codec_type') == 'audio':
            out.append({'序号': len(out), '采样率': int(s.get('sample_rate') or 48000), '声道': s.get('channels'),
                        '起点': _f(s.get('start_time')) - fs})
    return out


def frame_count(path):
    """真正会显示的帧数：数视频流的数据包，去掉标了「丢弃」(D) 的。
    达芬奇导出的 .mov 末尾常有一个丢弃包（第14镜 553 包 / 552 帧，第01镜原视频 289 / 288），只数包会多算一帧。"""
    out = subprocess.run(['ffprobe', '-v', 'error', '-select_streams', 'v:0', '-show_entries', 'packet=flags',
                          '-of', 'csv=p=0', path], capture_output=True, text=True, check=True).stdout
    return sum(1 for l in out.splitlines() if l.strip() and 'D' not in l)


def video_start(path):
    """第一条视频流第一帧相对文件起点的秒数（通常是 0）。"""
    j = info(path); fs = _f(j.get('format', {}).get('start_time'))
    for s in j.get('streams', []):
        if s.get('codec_type') == 'video': return _f(s.get('start_time')) - fs
    return 0.0
