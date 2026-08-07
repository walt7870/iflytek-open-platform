import opuslib_next as opus
import struct

RATE        = 16000
CHANNELS    = 1
FRAME_MS    = 20
SAMPLES_20MS = RATE * FRAME_MS // 1000          # 320 样点
MAX_BYTES   = 4000                              # Opus 建议上限

# 1. 创建编码器
enc = opus.Encoder(RATE, CHANNELS, opus.APPLICATION_AUDIO)

# 2. 把 PCM 流变成裸 Opus 帧流
def pcm_to_raw_opus(pcm_iter, out_file):
    """
    pcm_iter: 每次 yield 320 个 16-bit 小端样本（bytes 640）
    out_file: 写出的裸帧流句柄
    """
    for pcm_bytes in pcm_iter:
        packet = enc.encode(pcm_bytes, SAMPLES_20MS)
        # 直接写裸帧，不加长度、不加头
        out_file.write(packet)

# 3. 用法示例：从磁盘文件读
if __name__ == "__main__":
    with open("16k_1ch.pcm", "rb") as fin, open("audio_raw.opus", "wb") as fout:
        while True:
            pcm = fin.read(SAMPLES_20MS * 2)   # 16bit=2字节
            if not pcm:
                break
            pcm_to_raw_opus([pcm], fout)