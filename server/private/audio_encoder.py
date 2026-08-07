# -*- coding: utf-8 -*-
import importlib
import importlib.util
import os
import queue
import struct
# import subprocess
import sys
import threading

# Polyfill for imp module (removed in Python 3.12) required by speexdsp
try:
    import imp
except ImportError:
    import importlib.machinery
    import importlib.util
    import os
    import types
    
    imp = types.ModuleType('imp')
    
    # Constants
    imp.C_EXTENSION = 3
    imp.PY_SOURCE = 1
    imp.PY_COMPILED = 2
    imp.PKG_DIRECTORY = 5
    imp.C_BUILTIN = 6
    imp.PY_FROZEN = 7
    
    def get_suffixes():
        extensions = importlib.machinery.EXTENSION_SUFFIXES
        return [(ext, 'rb', imp.C_EXTENSION) for ext in extensions] + \
               [('.py', 'r', imp.PY_SOURCE), ('.pyc', 'rb', imp.PY_COMPILED)]

    def find_module(name, path=None):
        if isinstance(path, list):
            path = path[0] if path else None
        
        # Simple search in path or sys.path
        if path:
            search_paths = [path]
        else:
            search_paths = sys.path
            
        for p in search_paths:
            if not os.path.exists(p):
                continue
            
            # 1. Look for C extensions
            suffixes = importlib.machinery.EXTENSION_SUFFIXES + ['.so', '.dylib', '.pyd']
            for ext in suffixes:
                filepath = os.path.join(p, name + ext)
                if os.path.exists(filepath):
                    return (open(filepath, 'rb'), filepath, (ext, 'rb', imp.C_EXTENSION))
                # Try prefix _ if name doesn't have it
                if not name.startswith('_'):
                    filepath = os.path.join(p, '_' + name + ext)
                    if os.path.exists(filepath):
                        return (open(filepath, 'rb'), filepath, (ext, 'rb', imp.C_EXTENSION))

            # 2. Look for packages (directories with __init__.py)
            pkg_path = os.path.join(p, name)
            if os.path.isdir(pkg_path) and os.path.exists(os.path.join(pkg_path, '__init__.py')):
                return (None, pkg_path, ('', '', imp.PKG_DIRECTORY))
            
            # 3. Look for python source
            filepath = os.path.join(p, name + '.py')
            if os.path.exists(filepath):
                return (open(filepath, 'r'), filepath, ('.py', 'r', imp.PY_SOURCE))
                
        raise ImportError(f"No module named {name}")

    def load_module(name, file, pathname, description):
        suffix, mode, type_ = description
        if type_ == imp.PKG_DIRECTORY:
            spec = importlib.util.spec_from_file_location(name, os.path.join(pathname, '__init__.py'))
        elif type_ == imp.C_EXTENSION:
            spec = importlib.util.spec_from_file_location(name, pathname)
        else:
            spec = importlib.util.spec_from_file_location(name, pathname)

        if spec is None:
             raise ImportError(f"Could not load spec for {name}")
        
        if file:
            file.close()
            
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
        return module
    
    def load_dynamic(name, path, file=None):
        return load_module(name, file, path, (os.path.splitext(path)[1], 'rb', imp.C_EXTENSION))

    imp.find_module = find_module
    imp.load_module = load_module
    imp.load_dynamic = load_dynamic
    imp.get_suffixes = get_suffixes
    sys.modules['imp'] = imp

# Native library imports
HAS_SPEEX = False
speex_lib = None
SpeexBits = None

# 1. Try python speexdsp module
try:
    import speexdsp
    if hasattr(speexdsp, 'SpeexEncoder'):
        HAS_SPEEX = True
    else:
        try:
            from speexdsp import SpeexEncoder
            HAS_SPEEX = True
        except ImportError:
            # Fallback: try manual import of _speexdsp
            try:
                import _speexdsp
                if hasattr(_speexdsp, 'SpeexEncoder'):
                    speexdsp.SpeexEncoder = _speexdsp.SpeexEncoder
                    speexdsp.SpeexDecoder = _speexdsp.SpeexDecoder
                    HAS_SPEEX = True
            except (ImportError, AttributeError):
                pass
except (ImportError, AttributeError):
    pass

# 2. If python module missing, try ctypes with libspeex
if not HAS_SPEEX:
    import ctypes
    import ctypes.util

    # Try to find library
    lib_names = ['speex', 'libspeex']
    lib_path = None
    
    # Check ctypes.util
    for name in lib_names:
        lib_path = ctypes.util.find_library(name)
        if lib_path: break
        
    # Check common paths if not found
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
        try:
            speex_lib = ctypes.CDLL(lib_path)
            
            # Define SpeexBits struct
            class SpeexBitsStruct(ctypes.Structure):
                _fields_ = [
                    ("chars", ctypes.c_char_p),
                    ("nbBits", ctypes.c_int),
                    ("charPtr", ctypes.c_int),
                    ("bitPtr", ctypes.c_int),
                    ("owner", ctypes.c_int),
                    ("overflow", ctypes.c_int),
                    ("buf_size", ctypes.c_int),
                    ("reserved1", ctypes.c_int),
                    ("reserved2", ctypes.c_void_p),
                    ("padding", ctypes.c_byte * 128), # Safety padding
                ]
            SpeexBits = SpeexBitsStruct
            
            # Define function signatures
            speex_lib.speex_bits_init.argtypes = [ctypes.POINTER(SpeexBits)]
            speex_lib.speex_bits_reset.argtypes = [ctypes.POINTER(SpeexBits)]
            speex_lib.speex_bits_destroy.argtypes = [ctypes.POINTER(SpeexBits)]
            speex_lib.speex_bits_write.argtypes = [ctypes.POINTER(SpeexBits), ctypes.c_char_p, ctypes.c_int]
            speex_lib.speex_bits_write.restype = ctypes.c_int
            
            speex_lib.speex_lib_get_mode.argtypes = [ctypes.c_int]
            speex_lib.speex_lib_get_mode.restype = ctypes.c_void_p
            
            speex_lib.speex_encoder_init.argtypes = [ctypes.c_void_p]
            speex_lib.speex_encoder_init.restype = ctypes.c_void_p
            
            speex_lib.speex_encoder_destroy.argtypes = [ctypes.c_void_p]
            
            speex_lib.speex_encoder_ctl.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p]
            speex_lib.speex_encoder_ctl.restype = ctypes.c_int
            
            speex_lib.speex_encode_int.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_short), ctypes.POINTER(SpeexBits)]
            speex_lib.speex_encode_int.restype = ctypes.c_int
            
            # Decoder signatures
            speex_lib.speex_decoder_init.argtypes = [ctypes.c_void_p]
            speex_lib.speex_decoder_init.restype = ctypes.c_void_p
            
            speex_lib.speex_decoder_destroy.argtypes = [ctypes.c_void_p]
            
            speex_lib.speex_decoder_ctl.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p]
            speex_lib.speex_decoder_ctl.restype = ctypes.c_int
            
            speex_lib.speex_decode_int.argtypes = [ctypes.c_void_p, ctypes.POINTER(SpeexBits), ctypes.POINTER(ctypes.c_short)]
            speex_lib.speex_decode_int.restype = ctypes.c_int

            speex_lib.speex_bits_read_from.argtypes = [ctypes.POINTER(SpeexBits), ctypes.c_char_p, ctypes.c_int]
            
            # speex_bits_set_bit_buffer allows using an external buffer (avoiding size limits)
            speex_lib.speex_bits_set_bit_buffer.argtypes = [ctypes.POINTER(SpeexBits), ctypes.c_char_p, ctypes.c_int]
            
            speex_lib.speex_bits_remaining.argtypes = [ctypes.POINTER(SpeexBits)]
            speex_lib.speex_bits_remaining.restype = ctypes.c_int
            
            HAS_SPEEX = True
            print(f"[AudioEncoder] Loaded libspeex via ctypes: {lib_path}", file=sys.stderr)
            
        except Exception as e:
            print(f"[AudioEncoder] Failed to load libspeex ctypes: {e}", file=sys.stderr)
            HAS_SPEEX = False
    else:
        print("[AudioEncoder] Could not find libspeex library in search paths.", file=sys.stderr)

try:
    import opuslib
    HAS_OPUS = True
except ImportError:
    HAS_OPUS = False

SPEEX_GET_FRAME_SIZE = 3
SPEEX_SET_SAMPLING_RATE = 24

# 质量对应的字节数表 (参考 pre.go)
# Index 0-10 represents quality 0-10
ENC_NB_FRAME_NBYTES = [6, 10, 15, 20, 20, 28, 28, 38, 38, 46, 62]
ENC_WB_FRAME_NBYTES = [10, 15, 20, 25, 32, 42, 52, 60, 70, 86, 106]

class CtypesSpeexEncoderWrapper:
    def __init__(self, mode='wb', quality=7):
        print(f"[AudioEncoder] Initializing CtypesSpeexEncoderWrapper mode={mode} quality={quality}", file=sys.stderr)
        if not speex_lib:
            raise Exception("libspeex not loaded")
            
        self.bits = SpeexBits()
        speex_lib.speex_bits_init(ctypes.byref(self.bits))
        
        # Mode ID: 0=nb, 1=wb, 2=uwb
        mode_id = 1 if mode == 'wb' else 0
        mode_ptr = speex_lib.speex_lib_get_mode(mode_id)
        if not mode_ptr:
            raise Exception(f"Could not get speex mode {mode}")
            
        self.state = speex_lib.speex_encoder_init(mode_ptr)
        if not self.state:
            raise Exception("Could not init speex encoder")
            
        # Set quality
        # SPEEX_SET_QUALITY = 4
        c_quality = ctypes.c_int(quality)
        speex_lib.speex_encoder_ctl(self.state, 4, ctypes.byref(c_quality))
        
    def encode(self, shorts):
        # Reset bits
        speex_lib.speex_bits_reset(ctypes.byref(self.bits))
        
        # Prepare input
        input_array = (ctypes.c_short * len(shorts))(*shorts)
        
        # Encode
        speex_lib.speex_encode_int(self.state, input_array, ctypes.byref(self.bits))
        
        # Write bits to buffer
        # Max speex frame is usually small, 200 bytes is plenty for WB
        buf_size = 2000 
        out_buf = ctypes.create_string_buffer(buf_size)
        
        n_bytes = speex_lib.speex_bits_write(ctypes.byref(self.bits), out_buf, buf_size)
        
        if n_bytes > 0:
            return out_buf.raw[:n_bytes]
        else:
            return b''
        
    def __del__(self):
        if hasattr(self, 'state') and self.state:
            speex_lib.speex_encoder_destroy(self.state)
        if hasattr(self, 'bits'):
            speex_lib.speex_bits_destroy(ctypes.byref(self.bits))

class CtypesSpeexDecoderWrapper:
    def __init__(self, mode='wb', quality=None, is_xf_made=False):
        print(f"[AudioEncoder] Initializing CtypesSpeexDecoderWrapper mode={mode} quality={quality} is_xf_made={is_xf_made}", file=sys.stderr)
        if not speex_lib:
            raise Exception("libspeex not loaded")
            
        self.bits = SpeexBits()
        self.quality = quality
        self.is_xf_made = is_xf_made
        
        speex_lib.speex_bits_init(ctypes.byref(self.bits))
        
        # Mode ID: 0=nb, 1=wb, 2=uwb
        mode_id = 1 if mode == 'wb' else 0
        mode_ptr = speex_lib.speex_lib_get_mode(mode_id)
        if not mode_ptr:
            raise Exception(f"Could not get speex mode {mode}")
            
        self.state = speex_lib.speex_decoder_init(mode_ptr)
        if not self.state:
            raise Exception("Could not init speex decoder")
            
        # Set sampling rate (needed for some modes to init correctly, ref: pre.go)
        rate = 16000 if mode == 'wb' else 8000
        c_rate = ctypes.c_int(rate)
        speex_lib.speex_decoder_ctl(self.state, SPEEX_SET_SAMPLING_RATE, ctypes.byref(c_rate))

        # Determine frame size (needed for output buffer)
        # SPEEX_GET_FRAME_SIZE = 3
        frame_size = ctypes.c_int()
        # Note: decoder_ctl takes same constants as encoder_ctl usually
        speex_lib.speex_decoder_ctl(self.state, 3, ctypes.byref(frame_size)) 
        self.frame_size = frame_size.value
        if self.frame_size <= 0:
             self.frame_size = 320 if mode == 'wb' else 160
             
    def decode_xf(self, encoded_data, has_flag=True):
        """
        Decode XF custom format Speex stream.
        Structure: [1 byte flag] + [N bytes payload] + [1 byte flag] + [N bytes payload] ...
        If has_flag is False, assumes just [N bytes payload] + [N bytes payload] ...
        Using fixed frame size strategy as per XF specs (speex2pcm.py).
        """
        if not encoded_data:
            return b''
            
        # Determine frame size table based on mode
        # Note: self.frame_size is in samples (NB=160, WB=320). 
        # But ENC_*_FRAME_NBYTES tables are for payload bytes.
        if self.frame_size == 320: # WB
            nbytes_table = ENC_WB_FRAME_NBYTES
        else: # NB
            nbytes_table = ENC_NB_FRAME_NBYTES

        # Default quality 7 (Standard XF Speex uses Quality 7)
        target_quality = 7
        if self.quality is not None:
             target_quality = int(self.quality)
        target_quality = max(0, min(10, target_quality))
        
        # Fixed payload size based on target quality
        payload_nbytes = nbytes_table[target_quality]
        
        if has_flag:
            frame_total_size = payload_nbytes + 1 # +1 for flag byte
        else:
            frame_total_size = payload_nbytes
        
        print(f"[Speex] decode_xf start. Fixed framing: Q{target_quality} -> Payload {payload_nbytes} -> Total {frame_total_size} (Flag: {has_flag})", file=sys.stderr)
        
        offset = 0
        output_data = bytearray()
        out_buf = (ctypes.c_short * self.frame_size)()
        
        frame_count = 0
        data_len = len(encoded_data)
        
        while offset + frame_total_size <= data_len:
            # Fixed frame read
            if has_flag:
                # Skip 1 byte header (index 0), Payload starts at index 1
                payload = encoded_data[offset + 1 : offset + frame_total_size]
                
                # Debug: check flag byte
                flag_byte = encoded_data[offset]
                if flag_byte != payload_nbytes:
                    # Only log warning, do not change payload size (Strict Fixed Framing)
                    if frame_count < 5 or frame_count % 100 == 0:
                         print(f"[Speex] Frame {frame_count} flag mismatch: {flag_byte} != {payload_nbytes} (expected). Proceeding with fixed size.", file=sys.stderr)
                elif frame_count < 5: 
                    print(f"[Speex] Frame {frame_count} flag: {flag_byte} -> payload size: {payload_nbytes}", file=sys.stderr)
            else:
                # No flag, just payload
                payload = encoded_data[offset : offset + frame_total_size]
                if frame_count < 5:
                    print(f"[Speex] Frame {frame_count} raw payload size: {len(payload)}", file=sys.stderr)
            
            # Decode payload
            # Reset bits for each frame to ensure clean state
            # Note: speex_bits_read_from initializes the bits struct, so explicit reset is technically redundant but safe.
            speex_lib.speex_bits_reset(ctypes.byref(self.bits)) 
            
            c_payload = ctypes.create_string_buffer(payload)
            speex_lib.speex_bits_read_from(ctypes.byref(self.bits), c_payload, len(payload))
            
            ret = speex_lib.speex_decode_int(self.state, ctypes.byref(self.bits), out_buf)
            if ret == 0:
                output_data.extend(bytes(out_buf))
                frame_count += 1
            elif ret == -1:
                # End of stream?
                pass
            else:
                print(f"[Speex] decode_xf error at frame {frame_count}: {ret}", file=sys.stderr)
            
            offset += frame_total_size
        
        print(f"[Speex] decode_xf finished. Decoded {frame_count} frames, {len(output_data)} bytes.", file=sys.stderr)
        return output_data

    def decode(self, encoded_data):
        if not encoded_data:
            return b''
            
        if self.is_xf_made:
            # Check if we should assume raw frames (no flag)
            # This is handled by the caller usually, but if is_xf_made is set, 
            # we default to has_flag=True unless specified otherwise?
            # Actually, let's allow is_xf_made to be a dict or special value? 
            # Or just infer from data length? 
            # Ideally, decode() shouldn't be too smart. 
            # But NativeSpeexDecoder wrapper can be smart.
            return self.decode_xf(encoded_data, has_flag=True)
            
        # Load bits
        # Note: speex_bits_read_from copies data into the bits struct buffer
        c_data = ctypes.create_string_buffer(encoded_data)
        speex_lib.speex_bits_read_from(ctypes.byref(self.bits), c_data, len(encoded_data))
        
        output_data = bytearray()
        out_buf = (ctypes.c_short * self.frame_size)()
        
        # Loop while we have bits
        while speex_lib.speex_bits_remaining(ctypes.byref(self.bits)) > 0:
            ret = speex_lib.speex_decode_int(self.state, ctypes.byref(self.bits), out_buf)
            if ret == 0:
                output_data.extend(bytes(out_buf))
            elif ret == -1:
                # End of stream or error
                break
            elif ret == -2:
                # Corrupted stream?
                # This often happens at the end of a chunk due to padding bits.
                # We treat it as end of stream if we have already decoded something.
                if len(output_data) > 0:
                    # Suppress warning for likely padding issues
                    pass
                else:
                    print("[AudioEncoder] Warning: Speex decoder reported corrupted stream (Invalid Mode)", file=sys.stderr)
                break
            else:
                print(f"[AudioEncoder] Unknown return code: {ret}", file=sys.stderr)
                
        return output_data

    def decode_stream(self, encoded_data):
        """
        Decode a full stream of data using set_bit_buffer to avoid internal buffer size limits.
        Useful for decoding large concatenated streams.
        """
        if not encoded_data:
            return b''
            
        print(f"[AudioEncoder] decode_stream input: {len(encoded_data)} bytes", file=sys.stderr)
        
        # Use set_bit_buffer to point to our buffer directly
        c_data = ctypes.create_string_buffer(encoded_data)
        speex_lib.speex_bits_set_bit_buffer(ctypes.byref(self.bits), c_data, len(encoded_data))
        
        output_data = bytearray()
        out_buf = (ctypes.c_short * self.frame_size)()
        
        frame_count = 0
        while speex_lib.speex_bits_remaining(ctypes.byref(self.bits)) > 0:
            ret = speex_lib.speex_decode_int(self.state, ctypes.byref(self.bits), out_buf)
            if ret == 0:
                output_data.extend(bytes(out_buf))
                frame_count += 1
            elif ret == -1:
                print(f"[AudioEncoder] End of stream detected at frame {frame_count}", file=sys.stderr)
                break
            elif ret == -2:
                print(f"[AudioEncoder] Warning: Speex decoder reported corrupted stream at frame {frame_count}", file=sys.stderr)
                # Try to continue? Usually -2 means bad frame but we might find next sync?
                # But Speex bits are stream based, if one frame is corrupt, sync is lost usually.
                break
            else:
                 print(f"[AudioEncoder] Unknown decode return code: {ret} at frame {frame_count}", file=sys.stderr)
                 break
        
        print(f"[AudioEncoder] decode_stream finished. Decoded {frame_count} frames, {len(output_data)} bytes", file=sys.stderr)
        
        # Reset bits to detach from c_data and reset state
        speex_lib.speex_bits_reset(ctypes.byref(self.bits))
        return output_data
        
    def __del__(self):
        if hasattr(self, 'state') and self.state:
            speex_lib.speex_decoder_destroy(self.state)
        if hasattr(self, 'bits'):
            speex_lib.speex_bits_destroy(ctypes.byref(self.bits))

class NativeSpeexEncoder:
    """
    Native Speex encoder using speexdsp library or ctypes fallback.
    """
    def __init__(self, rate=16000, quality=7):
        self.frame_size = 320 # 20ms at 16kHz
        self.buffer = bytearray()
        
        # Determine mode based on rate
        mode = 'wb' if rate == 16000 else 'nb' # wb=16k, nb=8k
        print(f"[AudioEncoder] NativeSpeexEncoder init: rate={rate}, mode={mode}, quality={quality}", file=sys.stderr)
        
        # Adjust frame size for 8k if needed
        if rate == 8000:
            self.frame_size = 160
            
        # Try to use python module first, then ctypes
        try:
            if 'speexdsp' in sys.modules and hasattr(sys.modules['speexdsp'], 'SpeexEncoder'):
                print("[AudioEncoder] Using python speexdsp module", file=sys.stderr)
                self.enc = sys.modules['speexdsp'].SpeexEncoder(mode=mode, quality=quality)
                self.use_ctypes = False
            else:
                print("[AudioEncoder] Using ctypes libspeex wrapper", file=sys.stderr)
                self.enc = CtypesSpeexEncoderWrapper(mode=mode, quality=quality)
                self.use_ctypes = True
        except Exception as e:
            print(f"[AudioEncoder] Error loading speexdsp: {e}, falling back to ctypes", file=sys.stderr)
            # Last ditch attempt with ctypes if not already tried
            if speex_lib:
                self.enc = CtypesSpeexEncoderWrapper(mode=mode, quality=quality)
                self.use_ctypes = True
            else:
                raise e
        
    def encode(self, pcm_data):
        self.buffer.extend(pcm_data)
        output_frames = []
        
        # Process full frames
        bytes_per_frame = self.frame_size * 2 # 16-bit
        
        while len(self.buffer) >= bytes_per_frame:
            frame_bytes = self.buffer[:bytes_per_frame]
            del self.buffer[:bytes_per_frame]
            
            # Convert bytes to shorts (list of int)
            shorts = [int.from_bytes(frame_bytes[i:i+2], 'little', signed=True) 
                      for i in range(0, len(frame_bytes), 2)]
            
            # Encode
            packet = None
            if not self.use_ctypes:
                packet = self.enc.encode(shorts)
            else:
                packet = self.enc.encode(shorts)
                
            if packet:
                # print(f"[AudioEncoder] Encoded frame: {len(packet)} bytes", file=sys.stderr)
                output_frames.append(packet)
            else:
                print(f"[AudioEncoder] Warning: Empty packet encoded!", file=sys.stderr)
            
        return output_frames

    def finish(self):
        # Handle remaining data? Demo pads with 0s
        output_frames = []
        if len(self.buffer) > 0:
            bytes_per_frame = self.frame_size * 2
            padding_len = bytes_per_frame - len(self.buffer)
            self.buffer.extend(b'\x00' * padding_len)
            
            shorts = [int.from_bytes(self.buffer[i:i+2], 'little', signed=True) 
                      for i in range(0, len(self.buffer), 2)]
            if not self.use_ctypes:
                packet = self.enc.encode(shorts)
            else:
                packet = self.enc.encode(shorts)
            output_frames.append(packet)
            self.buffer = bytearray()
            
        return output_frames

class NativeSpeexDecoder:
    """
    Native Speex decoder using speexdsp library or ctypes fallback.
    """
    def __init__(self, rate=16000, quality=None, is_xf_made=False):
        # Determine mode based on rate
        mode = 'wb' if rate == 16000 else 'nb' # wb=16k, nb=8k
        print(f"[AudioEncoder] NativeSpeexDecoder init: rate={rate}, mode={mode}, quality={quality}, is_xf_made={is_xf_made}", file=sys.stderr)
        
        # If is_xf_made is True, we MUST use ctypes wrapper because it handles the custom framing
        if is_xf_made:
            print("[AudioEncoder] Using ctypes libspeex wrapper for XF Made Speex", file=sys.stderr)
            self.dec = CtypesSpeexDecoderWrapper(mode=mode, quality=quality, is_xf_made=is_xf_made)
            self.use_ctypes = True
            return

        # Try to use python module first, then ctypes
        try:
            if 'speexdsp' in sys.modules and hasattr(sys.modules['speexdsp'], 'SpeexDecoder'):
                print("[AudioEncoder] Using python speexdsp module for decoder", file=sys.stderr)
                self.dec = sys.modules['speexdsp'].SpeexDecoder(mode=mode)
                self.use_ctypes = False
            else:
                print("[AudioEncoder] Using ctypes libspeex wrapper for decoder", file=sys.stderr)
                self.dec = CtypesSpeexDecoderWrapper(mode=mode)
                self.use_ctypes = True
        except Exception as e:
            print(f"[AudioEncoder] Error loading speexdsp decoder: {e}, falling back to ctypes", file=sys.stderr)
            if speex_lib:
                self.dec = CtypesSpeexDecoderWrapper(mode=mode, quality=quality, is_xf_made=is_xf_made)
                self.use_ctypes = True
            else:
                raise e
                
    def decode(self, encoded_data):
        """
        Decode encoded data (bytes) to PCM (bytes).
        If using speexdsp, we might need to handle frame splitting if it expects single frames.
        But Ctypes wrapper handles multi-frame chunks.
        """
        if not encoded_data:
            return b''
            
        if self.use_ctypes:
            return self.dec.decode(encoded_data)
        else:
            # speexdsp decoder usually expects one frame at a time?
            # Or can it handle a stream? 
            # The python speexdsp wrapper documentation is scarce.
            # Assuming it behaves like the C wrapper or we just try.
            # If it fails, we might need to rely on ctypes.
            try:
                # Assuming .decode() takes bytes and returns bytes
                return self.dec.decode(encoded_data)
            except Exception as e:
                print(f"[AudioEncoder] speexdsp decode error: {e}", file=sys.stderr)
                return b''

    def decode_stream(self, encoded_data):
        """
        Decode a full stream of data.
        """
        if not encoded_data:
            return b''
            
        if self.use_ctypes:
            if hasattr(self.dec, 'decode_stream'):
                return self.dec.decode_stream(encoded_data)
            else:
                return self.dec.decode(encoded_data)
        else:
            # Python module fallback
            return self.decode(encoded_data)

class NativeOpusEncoder:
    """
    Native Opus encoder using opuslib.
    Matches logic from speex_opus_demo.py
    """
    def __init__(self, rate=16000, bitrate=16000):
        if not HAS_OPUS:
            raise ImportError("opuslib not found. Please install it with 'pip install opuslib'")

        self.rate = rate
        # 20ms frame size
        self.frame_size = int(rate * 0.02)
        self.buffer = bytearray()
        
        # Opuslib requires 16k, 24k, 48k usually. 
        if rate not in [8000, 12000, 16000, 24000, 48000]:
             print(f"[AudioEncoder] Warning: Non-standard Opus rate {rate}. Opuslib might fail.", file=sys.stderr)
             
        self.enc = opuslib.Encoder(rate, 1, 'audio') # 1 channel, 'audio' per demo
        try:
            # Check if bitrate is valid int
            if bitrate is not None:
                target_bitrate = int(bitrate)
                # Clamp bitrate to standard Opus range (500 to 512000)
                target_bitrate = max(500, min(512000, target_bitrate))
                self.enc.bitrate = target_bitrate
        except Exception as e:
            print(f"[AudioEncoder] Warning: Failed to set Opus bitrate to {bitrate}: {e}", file=sys.stderr)
        
    def encode(self, pcm_data):
        self.buffer.extend(pcm_data)
        output_frames = []
        
        bytes_per_frame = self.frame_size * 2
        
        while len(self.buffer) >= bytes_per_frame:
            frame_bytes = self.buffer[:bytes_per_frame]
            del self.buffer[:bytes_per_frame]
            
            # opuslib expects bytes, not list of shorts
            try:
                # IMPORTANT: opuslib.Encoder.encode takes (data, frame_size)
                # data length must match frame_size * channels * 2
                packet = self.enc.encode(bytes(frame_bytes), self.frame_size)
                output_frames.append(packet)
            except Exception as e:
                print(f"[Opus] Encode error: {e}")
                # Don't crash, just skip?
                
        return output_frames

    def finish(self):
        output_frames = []
        if len(self.buffer) > 0:
            bytes_per_frame = self.frame_size * 2
            padding_len = bytes_per_frame - len(self.buffer)
            self.buffer.extend(b'\x00' * padding_len)
            
            # opuslib expects bytes
            try:
                packet = self.enc.encode(bytes(self.buffer), self.frame_size)
                output_frames.append(packet)
            except Exception as e:
                print(f"[Opus] Finish encode error: {e}")
            self.buffer = bytearray()
            
        return output_frames

class NativeOpusDecoder:
    """
    Native Opus decoder using opuslib.
    Supports XF custom framing.
    """
    def __init__(self, rate=16000, channels=1):
        if not HAS_OPUS:
            raise ImportError("opuslib not found. Please install it with 'pip install opuslib'")

        self.rate = rate
        self.channels = channels
        self.dec = opuslib.Decoder(rate, channels)
        
        # Frame size in samples (per channel)
        # Standard XF Opus frames are 20ms
        # 8k: 160 samples
        # 16k: 320 samples
        self.frame_size = int(rate * 0.02)
        
    def decode(self, encoded_data, frame_size=None):
        if not encoded_data:
            return b''
            
        fs = frame_size if frame_size is not None else self.frame_size
        try:
            return self.dec.decode(encoded_data, fs)
        except Exception as e:
            print(f"[Opus] Decode error: {e}", file=sys.stderr)
            return b''
            
    def decode_xf(self, encoded_data):
        """
        Decode XF custom format Opus stream.
        Structure: [2 bytes length] + [N bytes payload] ...
        """
        if not encoded_data:
            return b''
            
        offset = 0
        output_data = bytearray()
        frame_count = 0
        
        data_len = len(encoded_data)
        
        # Debug: Print start of stream
        if data_len > 0:
            print(f"[Opus] decode_xf start. Data len: {data_len}. Header preview: {encoded_data[:16].hex()}", file=sys.stderr)
        
        while offset + 2 <= data_len:
            # Read 2-byte length header (Little Endian)
            # Standard XF Opus uses Little Endian length, but we support Big Endian fallback
            payload_len = int.from_bytes(encoded_data[offset:offset+2], 'little')
            is_le = True
            
            # Big Endian Fallback Logic
            # If LE length is suspiciously large, try BE.
            if payload_len > 2000:
                 payload_len_be = int.from_bytes(encoded_data[offset:offset+2], 'big')
                 if payload_len_be < 2000:
                      if frame_count == 0:
                          print(f"[Opus] Detected Big Endian Header: LE={payload_len}, BE={payload_len_be}", file=sys.stderr)
                      payload_len = payload_len_be
                      is_le = False
            
            # Debug log for first few frames
            if frame_count < 3:
                header_hex = encoded_data[offset:offset+2].hex()
                endian_str = "LE" if is_le else "BE"
                print(f"[Opus] Frame {frame_count} header: {header_hex} -> {endian_str}: {payload_len}", file=sys.stderr)
            
            # Safety check
            if payload_len > 2000:
                print(f"[Opus] Warning: Suspicious payload length {payload_len} at offset {offset}. Header: {encoded_data[offset:offset+2].hex()}", file=sys.stderr)
                # If length is huge, we probably lost sync. Break to avoid crash/hang.
                break
            
            # Padding skip (length 0)
            if payload_len == 0:
                 offset += 2
                 continue
                 
            if offset + 2 + payload_len > data_len:
                print(f"[Opus] Incomplete frame at offset {offset}. Needed {payload_len}, have {data_len - offset - 2}", file=sys.stderr)
                break
            
            payload = encoded_data[offset+2 : offset+2+payload_len]
            
            try:
                # opuslib decode
                pcm = self.dec.decode(payload, self.frame_size)
                output_data.extend(pcm)
                frame_count += 1
            except Exception as e:
                 print(f"[Opus] Decode error at frame {frame_count}: {e}", file=sys.stderr)
                 # If decode fails, maybe we are out of sync?
            
            offset += 2 + payload_len
            
        print(f"[Opus] decode_xf finished. Decoded {frame_count} frames, {len(output_data)} bytes.", file=sys.stderr)
        return output_data


# class FFmpegStreamAudioEncoder:
#     """
#     Real-time audio encoder using ffmpeg subprocess (Backup).
#     Converts PCM stream (16k, 16bit, mono) to Speex or Opus via ffmpeg.
#     """
#     def __init__(self, format_type='opus', rate=16000, bitrate=None, quality=None):
#         self.format_type = format_type
#         self.rate = rate
#         
#         # FFmpeg command setup
#         # Input: raw PCM, s16le, 16k, mono
#         cmd = ['ffmpeg', '-y', '-f', 's16le', '-ar', str(rate), '-ac', '1', '-i', 'pipe:0']
#         
#         if format_type == 'speex':
#             # Output: speex. 
#             # Note: ffmpeg 'speex' muxer usually outputs Ogg encapsulated speex.
#             # To get raw frames is hard with ffmpeg standard builds.
#             # We try to use 'ogg' format as it's the standard container for speex in ffmpeg
#             # For bitrate/quality: ffmpeg uses -qscale:a for quality or -b:a for bitrate
#             cmd.extend(['-c:a', 'libspeex'])
#             if quality is not None:
#                 # Map 0-10 to ffmpeg range if needed, or just pass. 
#                 # ffmpeg libspeex quality is 0-10.
#                 cmd.extend(['-global_quality', str(int(quality)*10)]) # Approximate mapping?
#                 # Actually libspeex uses -q option if supported, but ffmpeg wrapper varies.
#                 # Let's use -b:a if quality is not easy. 
#                 # Standard speex quality 7 is approx 15kbps-24kbps.
#                 pass 
#             # Force Ogg format as it's the standard container for speex in ffmpeg
#             cmd.extend(['-f', 'ogg']) 
#             
#         elif format_type == 'opus':
#             # Output: opus.
#             cmd.extend(['-c:a', 'libopus'])
#             # Default to 16k bitrate as per demo
#             target_bitrate = int(bitrate) if bitrate is not None else 16000
#             cmd.extend(['-b:a', str(target_bitrate)])
#             # Force 20ms frame size for Opus (standard for realtime)
#             cmd.extend(['-frame_duration', '20'])
#             # Force Ogg Opus
#             cmd.extend(['-f', 'ogg'])
#             
#         else:
#             raise ValueError(f"Unsupported format: {format_type}")
#             
#         cmd.append('pipe:1')
#         
#         # Start ffmpeg process
#         self.process = subprocess.Popen(
#             cmd,
#             stdin=subprocess.PIPE,
#             stdout=subprocess.PIPE,
#             stderr=subprocess.DEVNULL # Hide ffmpeg logs
#         )
#         
#     def encode(self, pcm_data):
#         """
#         Write PCM data to encoder and return available encoded data.
#         """
#         if not pcm_data:
#             return b''
#             
#         try:
#             # Write data to stdin
#             self.process.stdin.write(pcm_data)
#             self.process.stdin.flush()
#             return self._read_available()
#         except Exception as e:
#             print(f"FFmpeg encoding error: {e}")
#             return b''
# 
#     def _read_available(self):
#         # Try to read from stdout. 
#         # In a real sync call, we can't easily peek.
#         # We'll use a hack: set stdout to non-blocking? 
#         # Or just read a fixed buffer size and hope it doesn't block forever?
#         # Actually, let's just return nothing here and rely on a background reader if we had one.
#         # But for this task, I'll implement a simple reader that reads *once* with timeout if possible,
#         # or just reads blindly. 
#         # deadlock risk: if we write too much and don't read, ffmpeg blocks.
#         
#         # BETTER APPROACH:
#         # Just use peek/read1 if available in python 3.
#         # Or just don't use this class for production.
#         # I will return empty bytes here and rely on 'finish' to get data? No, that's not streaming.
#         
#         # Let's try to read 4096 bytes. If ffmpeg hasn't produced data, this blocks.
#         # This implementation is highly experimental.
#         return self.process.stdout.read(0) # Placeholder, effectively disabling output until I fix it.
# 
#     def finish(self):
#         """
#         Close input and read remaining output.
#         """
#         try:
#             self.process.stdin.close()
#             output = self.process.stdout.read()
#             self.process.wait()
#             return output
#         except:
#             return b''

class OggParser:
    """
    Simple Ogg page parser to extract raw packets from Ogg stream.
    Used to strip Ogg headers from FFmpeg output for engines requiring raw frames.
    """
    def __init__(self):
        self.buffer = bytearray()
        self.current_packet = bytearray()
    
    def process(self, chunk):
        self.buffer.extend(chunk)
        packets = []
        while True:
            # Look for OggS capture pattern
            if len(self.buffer) < 27:
                break
                
            if self.buffer[0:4] != b'OggS':
                # Skip garbage or find next OggS
                try:
                    idx = self.buffer.index(b'OggS', 1)
                    del self.buffer[:idx]
                    continue
                except ValueError:
                    # No OggS found, keep last 3 bytes just in case
                    del self.buffer[:-3]
                    break
            
            # We have OggS at 0. Check if we have full header
            header_type = self.buffer[5]
            page_segments = self.buffer[26]
            header_len = 27 + page_segments
            
            if len(self.buffer) < header_len:
                break # Wait for more data
                
            # Read segment table
            segment_table = self.buffer[27:27+page_segments]
            body_len = sum(segment_table)
            
            total_page_len = header_len + body_len
            if len(self.buffer) < total_page_len:
                break # Wait for body
                
            # Extract packets from body
            body = self.buffer[header_len:total_page_len]
            
            # Parse packets based on segment table
            seg_offset = 0
            
            # Check continuation flag (bit 0 of header_type)
            is_continuation = (header_type & 0x01) != 0
            
            if not is_continuation and self.current_packet:
                # We have a partial packet but this page is NOT a continuation.
                # This implies we missed a page or stream reset. Discard partial.
                self.current_packet = bytearray()
                
            # If is_continuation is True, we continue appending to self.current_packet
            # (assuming self.current_packet has the start, or we are recovering and might produce broken packet)
            
            for seg_len in segment_table:
                self.current_packet.extend(body[seg_offset:seg_offset+seg_len])
                seg_offset += seg_len
                
                if seg_len < 255:
                    # Packet finished
                    # Only emit if we have data (avoid empty packets if logic is weird)
                    if self.current_packet:
                        packets.append(bytes(self.current_packet))
                    self.current_packet = bytearray()
            
            # Consume the page
            del self.buffer[:total_page_len]
            
        return packets

# Re-implement StreamAudioEncoder properly with a reader thread to avoid deadlock
# class FFmpegStreamEncoder(FFmpegStreamAudioEncoder):
#     def __init__(self, *args, **kwargs):
#         super().__init__(*args, **kwargs)
#         self.output_queue = queue.Queue()
#         self.running = True
#         self.ogg_parser = OggParser()
#         self.packet_count = 0
#         self.reader_thread = threading.Thread(target=self._reader_loop)
#         self.reader_thread.daemon = True
#         self.reader_thread.start()
#         
#     def _reader_loop(self):
#         while self.running:
#             try:
#                 # Read small chunks
#                 chunk = self.process.stdout.read(1024)
#                 if not chunk:
#                     break
#                 
#                 # Parse Ogg to get raw packets
#                 packets = self.ogg_parser.process(chunk)
#                 for pkt in packets:
#                     self.packet_count += 1
#                     # Skip Ogg header (1) and Comment (2) packets to get raw frames
#                     if self.packet_count <= 2:
#                         continue
#                     self.output_queue.put(pkt)
#             except:
#                 break
#                 
#     def _read_available(self):
#         data = bytearray()
#         while not self.output_queue.empty():
#             try:
#                 data.extend(self.output_queue.get_nowait())
#             except queue.Empty:
#                 break
#         return bytes(data)
#         
#     def finish(self):
#         self.running = False
#         try:
#             self.process.stdin.close()
#         except:
#             pass
#         self.reader_thread.join(timeout=1.0)
#         # Get remaining
#         data = self._read_available()
#         # Also read remaining from stdout if process is still flushing
#         try:
#             rest = self.process.stdout.read()
#             if rest:
#                 packets = self.ogg_parser.process(rest)
#                 for pkt in packets:
#                     self.packet_count += 1
#                     if self.packet_count <= 2:
#                         continue
#                     data += pkt
#         except:
#             pass
#         return data

def StreamAudioEncoder(format_type='opus', rate=16000, bitrate=None, quality=None):
    """
    Factory function to create the appropriate audio encoder.
    Only supports native libraries (speexdsp, opuslib).
    """
    print(f"[AudioEncoder] Factory requested: format={format_type}, rate={rate}", file=sys.stderr)
    
    if format_type == 'speex':
        if HAS_SPEEX:
            # speexdsp expects int quality
            q = 7
            if quality is not None:
                try:
                    q = int(quality)
                except:
                    pass
            return NativeSpeexEncoder(rate=rate, quality=q)
        else:
            raise Exception("speexdsp library not found (HAS_SPEEX=False). Check server logs for [AudioEncoder] errors.")
            
    elif format_type == 'opus':
        if HAS_OPUS:
            b = 16000
            if bitrate is not None:
                try:
                    b = int(bitrate)
                except:
                    pass
            return NativeOpusEncoder(rate=rate, bitrate=b)
        else:
            raise Exception("opuslib library not found. Please install it to use Opus encoding.")
            
    else:
        raise ValueError(f"Unsupported format: {format_type}")
