#!/usr/bin/env python3
"""Assemble an emulator run into a ProRes 4444 + PCM .mov.
usage: build_video.py <rundir> <out.mov> <last field>

Each field in video.mkv (700x480 canvas, NTSC active picture) is presented from the start of its
active scan-out: its vblank time (frames.txt, CPU cycles) less the 240 active lines. The output is
constant 60000/1001 fps; output frame j shows the latest field presented at or before j*1001/60000 s.
In 480i the fields arrive at exactly that average rate, so they map 1:1; during the earlier
progressive (59.826 Hz) black screen an occasional field repeats. Audio is the emulator's SPU output
from power-on, cut where the field after <last field> would be presented. Video is scaled 2x
nearest-neighbour to 1400x960.
"""
import subprocess
import sys

CPU_HZ = 33868800
GPU_HZ = 53693175
LINE_S = 3413 / GPU_HZ
W, H = 700, 480


def main():
    run, out, last = sys.argv[1], sys.argv[2], int(sys.argv[3])
    rows = [l.split() for l in open(f'{run}/frames.txt')]
    pres = [int(r[1]) / CPU_HZ - 240 * LINE_S for r in rows]  # presentation time of field i+1
    end_t = pres[last]  # field last+1 is where we cut
    fps_num, fps_den = 60000, 1001
    n_out = -(-int(end_t * fps_num * 1000) // (fps_den * 1000))  # ceil: include the last field's frame
    dec = subprocess.Popen(['ffmpeg', '-loglevel', 'error', '-i', f'{run}/video.mkv', '-f', 'rawvideo',
                            '-pix_fmt', 'rgb24', '-'], stdout=subprocess.PIPE)
    enc = subprocess.Popen(['ffmpeg', '-loglevel', 'error', '-y',
                            '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-s', f'{W}x{H}', '-framerate', f'{fps_num}/{fps_den}',
                            '-i', '-',
                            '-f', 's16le', '-ar', '44100', '-ac', '2', '-i', f'{run}/audio.pcm',
                            '-t', f'{n_out * fps_den / fps_num:.6f}',
                            '-vf', 'scale=1400:960:flags=neighbor,format=yuv444p10le',
                            '-c:v', 'prores_ks', '-profile:v', '4', '-video_track_timescale', '60000',
                            '-c:a', 'pcm_s16le', out], stdin=subprocess.PIPE)
    black = bytes(W * H * 3)
    cur, cur_idx = black, -1
    fsize = W * H * 3
    used = 0
    for j in range(n_out):
        t = j * fps_den / fps_num
        while cur_idx + 1 <= last - 1 and pres[cur_idx + 1] <= t:
            buf = dec.stdout.read(fsize)
            if len(buf) < fsize:
                break
            cur = buf
            cur_idx += 1
        enc.stdin.write(cur)
        used += 1
    enc.stdin.close()
    enc.wait()
    dec.kill()
    print(f'{used} output frames ({used * fps_den / fps_num:.3f}s), last field shown {cur_idx + 1}')


if __name__ == '__main__':
    main()
