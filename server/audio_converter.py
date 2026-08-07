# -*- coding: utf-8 -*-

"""
音频转换工具模块
提供音频格式转换功能，将各种音频格式转换为WAV格式
"""

import os
import tempfile
from typing import Tuple, Optional

try:
    from pydub import AudioSegment
    PYDUB_AVAILABLE = True
except ImportError:
    PYDUB_AVAILABLE = False
    print("警告: pydub库未安装，音频转换功能将不可用。请运行: pip install pydub")


class AudioConverter:
    """
    音频转换器类
    支持将多种音频格式转换为WAV格式
    """
    
    # 支持的音频格式
    SUPPORTED_FORMATS = {
        '.mp3': 'mp3',
        '.wav': 'wav', 
        '.m4a': 'm4a',
        '.aac': 'aac',
        '.flac': 'flac',
        '.ogg': 'ogg',
        '.wma': 'wma',
        '.webm': 'webm',  # Added webm support
        '.pcm': 'raw'  # PCM需要特殊处理
    }
    
    @staticmethod
    def is_supported_format(file_path: str) -> bool:
        """
        检查文件格式是否支持
        
        Args:
            file_path: 音频文件路径
            
        Returns:
            bool: 是否支持该格式
        """
        if not PYDUB_AVAILABLE:
            return False
            
        _, ext = os.path.splitext(file_path.lower())
        return ext in AudioConverter.SUPPORTED_FORMATS
    
    @staticmethod
    def is_wav_or_pcm(file_path: str) -> bool:
        """
        检查文件是否已经是WAV或PCM格式
        
        Args:
            file_path: 音频文件路径
            
        Returns:
            bool: 是否为WAV或PCM格式
        """
        _, ext = os.path.splitext(file_path.lower())
        return ext in ['.wav', '.pcm']
    
    @staticmethod
    def convert_to_wav(input_file: str, output_file: Optional[str] = None) -> Tuple[str, Optional[str]]:
        """
        将音频文件转换为WAV格式
        
        Args:
            input_file: 输入音频文件路径
            output_file: 输出WAV文件路径，如果为None则自动生成临时文件
            
        Returns:
            Tuple[str, Optional[str]]: (输出文件路径, 错误信息)
        """
        if not PYDUB_AVAILABLE:
            return input_file, "pydub库未安装，无法进行音频转换"
        
        try:
            # 检查输入文件是否存在
            if not os.path.exists(input_file):
                return input_file, f"输入文件不存在: {input_file}"
            
            # 如果已经是WAV或PCM格式，直接返回
            if AudioConverter.is_wav_or_pcm(input_file):
                print(f"[音频转换] 文件已经是WAV/PCM格式，无需转换: {input_file}")
                return input_file, None
            
            # 获取文件扩展名
            _, ext = os.path.splitext(input_file.lower())
            
            # 检查是否支持该格式
            if not AudioConverter.is_supported_format(input_file):
                return input_file, f"不支持的音频格式: {ext}"
            
            # 生成输出文件路径
            if output_file is None:
                temp_fd, output_file = tempfile.mkstemp(suffix='.wav', prefix='converted_')
                os.close(temp_fd)  # 关闭文件描述符，只使用文件路径
            
            print(f"[音频转换] 开始转换: {input_file} -> {output_file}")
            
            # 加载音频文件
            if ext == '.pcm':
                # PCM文件需要指定采样率和声道数
                audio = AudioSegment.from_file(
                    input_file, 
                    format="raw",
                    frame_rate=16000,  # 默认16kHz采样率
                    channels=1,        # 默认单声道
                    sample_width=2     # 默认16位
                )
            else:
                # 其他格式直接加载
                format_name = AudioConverter.SUPPORTED_FORMATS[ext]
                audio = AudioSegment.from_file(input_file, format=format_name)
            
            # 转换为WAV格式
            # 设置为16kHz采样率，单声道，16位深度（API要求的格式）
            audio = audio.set_frame_rate(16000).set_channels(1).set_sample_width(2)
            
            # 导出为WAV文件
            audio.export(output_file, format="wav")
            
            print(f"[音频转换] 转换完成: {output_file}")
            print(f"[音频转换] 文件大小: {os.path.getsize(output_file)} 字节")
            
            return output_file, None
            
        except Exception as e:
            error_msg = f"音频转换失败: {str(e)}"
            print(f"[音频转换] {error_msg}")
            return input_file, error_msg

    @staticmethod
    def convert_to_speex(input_file: str, output_file: Optional[str] = None) -> Tuple[str, Optional[str]]:
        """
        Convert audio file to Speex (Ogg Speex WB)
        """
        if not PYDUB_AVAILABLE:
            return input_file, "pydub库未安装"
        try:
            if not os.path.exists(input_file):
                return input_file, f"输入文件不存在: {input_file}"
            
            if output_file is None:
                temp_fd, output_file = tempfile.mkstemp(suffix='.spx', prefix='converted_')
                os.close(temp_fd)
            
            print(f"[音频转换] 开始转换为Speex: {input_file} -> {output_file}")
            
            # Load
            _, ext = os.path.splitext(input_file.lower())
            if ext == '.pcm':
                audio = AudioSegment.from_file(input_file, format='raw', frame_rate=16000, channels=1, sample_width=2)
            else:
                audio = AudioSegment.from_file(input_file)
            
            # Resample to 16k mono
            audio = audio.set_frame_rate(16000).set_channels(1).set_sample_width(2)
            
            # Export using libspeex
            audio.export(output_file, format='speex', codec='libspeex', parameters=['-b:a', '24k'])
            print(f"[音频转换] Speex转换完成: {output_file}")
            return output_file, None
        except Exception as e:
            error_msg = f"Speex转换失败: {str(e)}"
            print(f"[音频转换] {error_msg}")
            return input_file, error_msg

    @staticmethod
    def convert_to_opus(input_file: str, output_file: Optional[str] = None) -> Tuple[str, Optional[str]]:
        """
        Convert audio file to Opus (Ogg Opus WB)
        """
        if not PYDUB_AVAILABLE:
            return input_file, "pydub库未安装"
        try:
            if not os.path.exists(input_file):
                return input_file, f"输入文件不存在: {input_file}"

            if output_file is None:
                temp_fd, output_file = tempfile.mkstemp(suffix='.opus', prefix='converted_')
                os.close(temp_fd)
            
            print(f"[音频转换] 开始转换为Opus: {input_file} -> {output_file}")
            
            # Load
            _, ext = os.path.splitext(input_file.lower())
            if ext == '.pcm':
                audio = AudioSegment.from_file(input_file, format='raw', frame_rate=16000, channels=1, sample_width=2)
            else:
                audio = AudioSegment.from_file(input_file)
            
            # Resample to 16k mono
            audio = audio.set_frame_rate(16000).set_channels(1).set_sample_width(2)
            
            # Export using libopus
            # Bitrate set to 16k to match engine expectations for 16k sampling rate
            audio.export(output_file, format='opus', codec='libopus', parameters=['-b:a', '16k', '-vbr', 'on'])
            print(f"[音频转换] Opus转换完成: {output_file}")
            return output_file, None
        except Exception as e:
            error_msg = f"Opus转换失败: {str(e)}"
            print(f"[音频转换] {error_msg}")
            return input_file, error_msg


    @staticmethod
    def convert_to_pcm_raw(input_file: str, output_file: Optional[str] = None) -> Tuple[str, Optional[str]]:
        if not PYDUB_AVAILABLE:
            return input_file, "pydub库未安装，无法进行音频转换"
        try:
            if not os.path.exists(input_file):
                return input_file, f"输入文件不存在: {input_file}"
            _, ext = os.path.splitext(input_file.lower())
            if ext == '.pcm':
                return input_file, None
            if not AudioConverter.is_supported_format(input_file):
                return input_file, f"不支持的音频格式: {ext}"
            if output_file is None:
                temp_fd, output_file = tempfile.mkstemp(suffix='.pcm', prefix='converted_')
                os.close(temp_fd)
            print(f"[音频转换] 开始转换为PCM: {input_file} -> {output_file}")
            if ext == '.wav':
                audio = AudioSegment.from_file(input_file, format='wav')
            elif ext == '.pcm':
                audio = AudioSegment.from_file(input_file, format='raw', frame_rate=16000, channels=1, sample_width=2)
            else:
                format_name = AudioConverter.SUPPORTED_FORMATS[ext]
                audio = AudioSegment.from_file(input_file, format=format_name)
            audio = audio.set_frame_rate(16000).set_channels(1).set_sample_width(2)
            with open(output_file, 'wb') as fp:
                fp.write(audio.raw_data)
            print(f"[音频转换] PCM转换完成: {output_file}")
            return output_file, None
        except Exception as e:
            error_msg = f"音频转换失败: {str(e)}"
            print(f"[音频转换] {error_msg}")
            return input_file, error_msg
    
    @staticmethod
    def get_audio_info(file_path: str) -> dict:
        """
        获取音频文件信息
        
        Args:
            file_path: 音频文件路径
            
        Returns:
            dict: 音频文件信息
        """
        if not PYDUB_AVAILABLE:
            return {"error": "pydub库未安装"}
        
        try:
            _, ext = os.path.splitext(file_path.lower())
            
            if ext == '.pcm':
                # PCM文件信息需要手动计算
                file_size = os.path.getsize(file_path)
                duration_seconds = file_size / (16000 * 2)  # 假设16kHz, 16位
                return {
                    "format": "PCM",
                    "duration_seconds": duration_seconds,
                    "frame_rate": 16000,
                    "channels": 1,
                    "sample_width": 2,
                    "file_size": file_size
                }
            else:
                format_name = AudioConverter.SUPPORTED_FORMATS.get(ext, 'unknown')
                audio = AudioSegment.from_file(file_path, format=format_name)
                
                return {
                    "format": ext.upper().replace('.', ''),
                    "duration_seconds": len(audio) / 1000.0,
                    "frame_rate": audio.frame_rate,
                    "channels": audio.channels,
                    "sample_width": audio.sample_width,
                    "file_size": os.path.getsize(file_path)
                }
                
        except Exception as e:
            return {"error": f"获取音频信息失败: {str(e)}"}
