import os
import sys
import time

# Add current directory to path
sys.path.append(os.path.dirname(os.path.abspath(__file__)))

print("Starting Opus encoding test...", flush=True)

try:
    import opuslib
    print(f"opuslib imported successfully: {opuslib.__file__}", flush=True)
except ImportError:
    print("opuslib not found!", flush=True)
    sys.exit(1)

from audio_encoder import NativeOpusEncoder


def test_opus_encoding():
    print("Testing NativeOpusEncoder...", flush=True)
    
    # Create dummy PCM data (16k, 16bit, mono)
    # 0.1 second of silence/tone
    rate = 16000
    duration = 0.1
    num_samples = int(rate * duration)
    # Generate silence
    pcm_data = b'\x00\x00' * num_samples
    
    print(f"Generated {len(pcm_data)} bytes of PCM data ({duration}s)", flush=True)
    
    try:
        encoder = NativeOpusEncoder(rate=rate, bitrate=16000)
        print("Encoder initialized.", flush=True)
    except Exception as e:
        print(f"Failed to initialize encoder: {e}", flush=True)
        return

    # Encode
    start_time = time.time()
    encoded_frames = encoder.encode(pcm_data)
    remaining = encoder.finish()
    encoded_frames.extend(remaining)
    end_time = time.time()
    
    print(f"Encoding took {end_time - start_time:.4f}s", flush=True)
    print(f"Encoded {len(encoded_frames)} frames.", flush=True)
    
    if not encoded_frames:
        print("Error: No frames encoded.", flush=True)
        return

    # Decode check
    decoder = opuslib.Decoder(rate, 1)
    decoded_pcm = bytearray()
    
    try:
        for i, frame in enumerate(encoded_frames):
            # Frame size for 20ms at 16k is 320 samples
            # Note: opuslib.Decoder.decode returns bytes
            decoded_frame = decoder.decode(frame, 320)
            decoded_pcm.extend(decoded_frame)
            if i == 0:
                print(f"First frame decoded size: {len(decoded_frame)} bytes", flush=True)
                print(f"First frame encoded size: {len(frame)} bytes", flush=True)
            
        print(f"Decoded total size: {len(decoded_pcm)} bytes", flush=True)
        
        expected_size = num_samples * 2
        # Align to frame size (320 samples * 2 bytes = 640 bytes)
        # 0.1s = 1600 samples = 5 frames exactly.
        print(f"Expected size: {expected_size} bytes", flush=True)
        
        if abs(len(decoded_pcm) - expected_size) < 640: 
            print("SUCCESS: Decoded size matches expected.", flush=True)
        else:
            print("WARNING: Decoded size mismatch.", flush=True)
            
    except Exception as e:
        print(f"Decoding failed: {e}", flush=True)

if __name__ == "__main__":
    test_opus_encoding()
