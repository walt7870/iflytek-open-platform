
import ctypes
import ctypes.util
import sys
import os

def check_speex():
    lib_names = ['speex', 'libspeex']
    lib_path = None
    
    for name in lib_names:
        lib_path = ctypes.util.find_library(name)
        if lib_path: break
        
    if not lib_path:
        search_paths = [
            os.path.join(sys.prefix, 'lib'),
            '/opt/homebrew/lib',
            '/usr/local/lib',
            '/usr/lib'
        ]
        for p in search_paths:
            for name in ['libspeex.dylib', 'libspeex.1.dylib', 'libspeex.so', 'libspeex.so.1']:
                full = os.path.join(p, name)
                if os.path.exists(full):
                    lib_path = full
                    break
            if lib_path: break
            
    if lib_path:
        print(f"Found libspeex at: {lib_path}")
        try:
            speex_lib = ctypes.CDLL(lib_path)
            print("Successfully loaded libspeex")
            
            # Check for decoder functions
            if hasattr(speex_lib, 'speex_decoder_init'):
                print("speex_decoder_init found")
            else:
                print("speex_decoder_init NOT found")
                
            if hasattr(speex_lib, 'speex_bits_read_from'):
                print("speex_bits_read_from found")
            else:
                print("speex_bits_read_from NOT found")
                
        except Exception as e:
            print(f"Failed to load libspeex: {e}")
    else:
        print("Could not find libspeex")

if __name__ == "__main__":
    check_speex()
