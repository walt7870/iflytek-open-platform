
import ctypes
import os
import sys

# Add current directory to path
sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from audio_encoder import NativeSpeexDecoder


def test_speex_decoding():
    # test_dir = "../../doc/离线私有化/听写/test"
    base_dir = os.path.dirname(os.path.abspath(__file__))
    project_root = os.path.dirname(os.path.dirname(base_dir))
    test_dir = os.path.join(project_root, "doc/离线私有化/听写/test")
    input_file = os.path.join(test_dir, "test.speex")
    expected_output_file = os.path.join(test_dir, "test.pcm")
    
    if not os.path.exists(input_file):
        print(f"Error: {input_file} not found")
        return

    print(f"Reading {input_file}...")
    with open(input_file, 'rb') as f:
        speex_data = f.read()
        
    print(f"Initializing NativeSpeexDecoder (rate=16000, quality=7, is_xf_made=True)...")
    decoder = NativeSpeexDecoder(rate=16000, quality=7, is_xf_made=True)
    
    print(f"Decoding {len(speex_data)} bytes...")
    # Inspect first few bytes to see what the flag byte is
    print(f"First 5 bytes of data: {[b for b in speex_data[:5]]}")
    # We know frame size is 61 (60 payload + 1 flag)
    # Print first 5 flag bytes
    for i in range(5):
        offset = i * 61
        if offset < len(speex_data):
            print(f"Frame {i} Flag Byte: {speex_data[offset]}")

    pcm_data = decoder.decode(speex_data)
    
    print(f"Decoded {len(pcm_data)} bytes.")
    
    if os.path.exists(expected_output_file):
        with open(expected_output_file, 'rb') as f:
            expected_pcm = f.read()
            
        if len(pcm_data) != len(expected_pcm):
            print(f"FAIL: Length mismatch. Expected {len(expected_pcm)}, got {len(pcm_data)}")
        else:
            if pcm_data == expected_pcm:
                print("SUCCESS: Decoded data matches test.pcm exactly.")
            else:
                print("FAIL: Content mismatch.")
                # Find first mismatch
                for i in range(len(pcm_data)):
                    if pcm_data[i] != expected_pcm[i]:
                        print(f"First mismatch at byte {i}: expected {expected_pcm[i]}, got {pcm_data[i]}")
                        break
    else:
        print(f"Warning: {expected_output_file} not found, cannot verify correctness.")

if __name__ == "__main__":
    test_speex_decoding()
