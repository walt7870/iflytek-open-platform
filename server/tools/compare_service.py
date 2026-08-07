# -*- coding: utf-8 -*-
"""
识别对比服务
提供文件上传、临时保存和调用比较脚本的功能
"""

import logging
import os
import re
import subprocess
import sys
import tempfile
import time
import uuid
from datetime import datetime

import chardet
from flask import Blueprint, current_app, jsonify, render_template, request
from werkzeug.utils import secure_filename

# 创建蓝图
tools_bp = Blueprint('tools', __name__)

# 配置日志
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

class CompareService:
    """识别对比服务类"""
    
    def __init__(self):
        """初始化服务"""
        self.allowed_extensions = set()  # 允许所有文件类型
        self.max_file_size = 10 * 1024 * 1024  # 最大文件大小 10MB
        self.temp_dir = None
        self._init_temp_dir()
    
    def _init_temp_dir(self):
        """初始化临时目录"""
        try:
            # 创建临时目录用于存储上传的文件
            self.temp_dir = os.path.join(tempfile.gettempdir(), 'speech_compare')
            if not os.path.exists(self.temp_dir):
                os.makedirs(self.temp_dir, exist_ok=True)
            logger.info(f"临时目录初始化成功: {self.temp_dir}")
        except Exception as e:
            logger.error(f"临时目录初始化失败: {str(e)}")
            raise
    
    def _detect_and_convert_encoding(self, file_content):
        """检测文件编码并转换为UTF-8"""
        try:
            # 检测编码
            detected = chardet.detect(file_content)
            encoding = detected.get('encoding', 'utf-8')
            confidence = detected.get('confidence', 0)
            
            logger.info(f"检测到文件编码: {encoding}, 置信度: {confidence}")
            
            # 如果检测到的编码不是UTF-8，则转换
            if encoding and encoding.lower() != 'utf-8':
                try:
                    # 先用检测到的编码解码
                    text = file_content.decode(encoding)
                    # 再用UTF-8编码
                    return text.encode('utf-8')
                except (UnicodeDecodeError, UnicodeEncodeError) as e:
                    logger.warning(f"编码转换失败，使用原始内容: {str(e)}")
                    return file_content
            else:
                return file_content
                
        except Exception as e:
            logger.warning(f"编码检测失败，使用原始内容: {str(e)}")
            return file_content
    
    def _allowed_file(self, filename):
        """检查文件扩展名是否允许"""
        # 如果没有扩展名限制，允许所有文件
        if not self.allowed_extensions:
            return True
        return '.' in filename and \
               filename.rsplit('.', 1)[1].lower() in self.allowed_extensions
    
    def _validate_file(self, file):
        """验证上传的文件"""
        if not file:
            raise ValueError("未选择文件")
        
        if file.filename == '':
            raise ValueError("文件名为空")
        
        if not self._allowed_file(file.filename):
            if self.allowed_extensions:
                raise ValueError(f"不支持的文件类型，仅支持: {', '.join(self.allowed_extensions)}")
            else:
                raise ValueError("文件格式验证失败")
        
        # 检查文件大小（如果可能的话）
        file.seek(0, 2)  # 移动到文件末尾
        file_size = file.tell()
        file.seek(0)  # 重置到文件开头
        
        if file_size > self.max_file_size:
            raise ValueError(f"文件大小超过限制 ({self.max_file_size // (1024*1024)}MB)")
        
        return True
    
    def _save_temp_file(self, file, prefix):
        """保存临时文件"""
        try:
            # 生成唯一的文件名
            timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            unique_id = str(uuid.uuid4())[:8]
            filename = secure_filename(file.filename)
            name, ext = os.path.splitext(filename)
            
            temp_filename = f"{prefix}_{timestamp}_{unique_id}{ext}"
            temp_filepath = os.path.join(self.temp_dir, temp_filename)
            
            # 读取文件内容
            file_content = file.read()
            
            # 检测并转换编码
            converted_content = self._detect_and_convert_encoding(file_content)
            
            # 保存转换后的文件
            with open(temp_filepath, 'wb') as f:
                f.write(converted_content)
            
            logger.info(f"文件保存成功: {temp_filepath}")
            
            return temp_filepath
        except Exception as e:
            logger.error(f"保存临时文件失败: {str(e)}")
            raise ValueError(f"保存文件失败: {str(e)}")
    
    def _get_compare_script_path(self):
        """获取比较脚本的路径"""
        # 获取当前文件的目录
        current_dir = os.path.dirname(os.path.abspath(__file__))
        # 向上两级目录，然后进入script目录
        script_path = os.path.join(current_dir, '..', 'script', 'compare.py')
        script_path = os.path.abspath(script_path)
        
        if not os.path.exists(script_path):
            raise FileNotFoundError(f"比较脚本不存在: {script_path}")
        
        return script_path
    
    def _run_compare_script(self, result_file_path, label_file_path, result_display_name=None, label_display_name=None):
        """运行比较脚本"""
        try:
            script_path = self._get_compare_script_path()
            
            # 构建命令
            cmd = [
                sys.executable,
                script_path,
                result_file_path,
                label_file_path
            ]
            if result_display_name or label_display_name:
                cmd.extend([
                    result_display_name or os.path.basename(result_file_path),
                    label_display_name or os.path.basename(label_file_path),
                ])
            
            logger.info(f"执行命令: {' '.join(cmd)}")
            
            # 执行脚本
            result = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=300,  # 5分钟超时
                cwd=os.path.dirname(script_path)  # 设置工作目录为脚本所在目录
            )
            
            if result.returncode != 0:
                error_msg = result.stderr if result.stderr else "脚本执行失败"
                logger.error(f"脚本执行失败: {error_msg}")
                raise RuntimeError(f"比较脚本执行失败: {error_msg}")
            
            # 返回输出结果
            output = result.stdout if result.stdout else "比较完成，但没有输出结果"
            logger.info("比较脚本执行成功")
            
            return output
            
        except subprocess.TimeoutExpired:
            logger.error("脚本执行超时")
            raise RuntimeError("比较脚本执行超时，请检查文件大小或内容")
        except Exception as e:
            logger.error(f"执行比较脚本时发生错误: {str(e)}")
            raise RuntimeError(f"执行比较脚本失败: {str(e)}")
    
    def _cleanup_temp_files(self, *file_paths):
        """清理临时文件"""
        for file_path in file_paths:
            try:
                if file_path and os.path.exists(file_path):
                    os.remove(file_path)
                    logger.info(f"临时文件已删除: {file_path}")
            except Exception as e:
                logger.warning(f"删除临时文件失败: {file_path}, 错误: {str(e)}")

    def _normalize_compare_key(self, filename, role):
        """把同一条音频的识别/标注文件名归一成可匹配的key。"""
        stem = os.path.splitext(os.path.basename(filename or ''))[0].lower()
        key = re.sub(r'[\s\[\]\(\)（）]+', '_', stem)
        key = re.sub(r'_+', '_', key).strip('._- ')

        role_suffixes = {
            'recognition': [
                'recognition_result', 'recognize_result', 'asr_result',
                'result', 'recognition', 'recognize', 'rec', 'asr', 'hyp',
                '识别结果', '识别', '结果'
            ],
            'annotation': [
                'annotation_result', 'label_result', 'reference_result',
                'annotation', 'label', 'reference', 'truth', 'ref', 'gt',
                'biaozhu', '标注结果', '标注', '参考', '答案'
            ],
        }

        for suffix in sorted(role_suffixes.get(role, []), key=len, reverse=True):
            for sep in ('_', '-', '.', ' ', ''):
                token = f'{sep}{suffix}'
                if key.endswith(token) and len(key) > len(token):
                    return key[:-len(token)].strip('._- ')

        return key

    def _build_batch_pairs(self, recognition_files, annotation_files):
        """根据归一化文件名构建批量对比映射。"""
        annotation_map = {}
        for annotation_file in annotation_files:
            key = self._normalize_compare_key(annotation_file.filename, 'annotation')
            annotation_map.setdefault(key, []).append(annotation_file)

        items = []
        used_annotation_ids = set()

        for index, recognition_file in enumerate(recognition_files, start=1):
            key = self._normalize_compare_key(recognition_file.filename, 'recognition')
            candidates = annotation_map.get(key, [])
            item = {
                'index': index,
                'key': key,
                'recognition_name': recognition_file.filename,
                'annotation_name': '',
                'status': 'pending',
                'result': '',
                'error': '',
            }

            if len(candidates) == 1:
                item['annotation_file'] = candidates[0]
                item['annotation_name'] = candidates[0].filename
                used_annotation_ids.add(id(candidates[0]))
            elif len(candidates) > 1:
                item['status'] = 'failed'
                item['error'] = '标注文件匹配不唯一，请调整文件名后重试'
                item['annotation_name'] = '、'.join(file.filename for file in candidates)
            else:
                item['status'] = 'unmatched'
                item['error'] = '未找到同名标注文件'

            items.append(item)

        unused_annotations = [
            file.filename for file in annotation_files
            if id(file) not in used_annotation_ids
        ]

        return items, unused_annotations

    def compare_batch(self, recognition_files, annotation_files, max_files=50):
        """批量比较识别结果文件和标注文件。"""
        recognition_files = [file for file in recognition_files if file and file.filename]
        annotation_files = [file for file in annotation_files if file and file.filename]

        if not recognition_files or not annotation_files:
            return {
                'success': False,
                'error': '请上传识别结果文件和标注文件',
                'message': '文件验证失败',
            }

        if len(recognition_files) > max_files or len(annotation_files) > max_files:
            return {
                'success': False,
                'error': f'批量文件数量不能超过 {max_files} 个',
                'message': '文件验证失败',
            }

        items, unused_annotations = self._build_batch_pairs(recognition_files, annotation_files)

        for item in items:
            annotation_file = item.pop('annotation_file', None)
            if not annotation_file:
                continue

            recognition_file = recognition_files[item['index'] - 1]
            recognition_file.seek(0)
            annotation_file.seek(0)
            result = self.compare_files(recognition_file, annotation_file)

            if result.get('success'):
                item['status'] = 'success'
                item['result'] = result.get('result', '')
            else:
                item['status'] = 'failed'
                item['error'] = result.get('error') or result.get('message') or '对比失败'

        summary = {
            'total': len(items),
            'success': sum(1 for item in items if item['status'] == 'success'),
            'failed': sum(1 for item in items if item['status'] == 'failed'),
            'unmatched': sum(1 for item in items if item['status'] == 'unmatched'),
            'unused_annotation': len(unused_annotations),
        }

        return {
            'success': summary['success'] > 0,
            'message': '批量对比完成',
            'summary': summary,
            'items': items,
            'unused_annotations': unused_annotations,
        }
    
    def compare_files(self, result_file, label_file):
        """
        比较识别结果文件和标注文件
        
        Args:
            result_file: 识别结果文件对象
            label_file: 标注文件对象
            
        Returns:
            dict: 包含比较结果的字典
        """
        result_file_path = None
        label_file_path = None
        
        try:
            # 验证文件
            self._validate_file(result_file)
            self._validate_file(label_file)
            
            # 保存临时文件
            result_file_path = self._save_temp_file(result_file, 'result')
            label_file_path = self._save_temp_file(label_file, 'label')
            
            # 执行比较脚本
            compare_result = self._run_compare_script(
                result_file_path,
                label_file_path,
                result_file.filename,
                label_file.filename,
            )
            
            return {
                'success': True,
                'result': compare_result,
                'message': '比较完成'
            }
            
        except ValueError as e:
            # 文件验证错误
            logger.warning(f"文件验证失败: {str(e)}")
            return {
                'success': False,
                'error': str(e),
                'message': '文件验证失败'
            }
        except (FileNotFoundError, RuntimeError) as e:
            # 脚本执行错误
            logger.error(f"脚本执行错误: {str(e)}")
            return {
                'success': False,
                'error': str(e),
                'message': '比较执行失败'
            }
        except Exception as e:
            # 其他未知错误
            logger.error(f"未知错误: {str(e)}")
            return {
                'success': False,
                'error': f"系统错误: {str(e)}",
                'message': '系统错误'
            }
        finally:
            self._cleanup_temp_files(result_file_path, label_file_path)
    
    def get_temp_dir_info(self):
        """获取临时目录信息"""
        try:
            if not os.path.exists(self.temp_dir):
                return {
                    'exists': False,
                    'path': self.temp_dir
                }
            
            files = os.listdir(self.temp_dir)
            total_size = 0
            
            for file in files:
                file_path = os.path.join(self.temp_dir, file)
                if os.path.isfile(file_path):
                    total_size += os.path.getsize(file_path)
            
            return {
                'exists': True,
                'path': self.temp_dir,
                'file_count': len(files),
                'total_size': total_size
            }
        except Exception as e:
            logger.error(f"获取临时目录信息失败: {str(e)}")
            return {
                'exists': False,
                'error': str(e)
            }
    
    def cleanup_old_temp_files(self, max_age_hours=24):
        """清理过期的临时文件"""
        try:
            if not os.path.exists(self.temp_dir):
                return {'cleaned': 0, 'message': '临时目录不存在'}
            
            import time
            current_time = time.time()
            max_age_seconds = max_age_hours * 3600
            cleaned_count = 0
            
            for filename in os.listdir(self.temp_dir):
                file_path = os.path.join(self.temp_dir, filename)
                if os.path.isfile(file_path):
                    file_age = current_time - os.path.getmtime(file_path)
                    if file_age > max_age_seconds:
                        try:
                            os.remove(file_path)
                            cleaned_count += 1
                            logger.info(f"已清理过期文件: {filename}")
                        except Exception as e:
                            logger.warning(f"清理文件失败: {filename}, 错误: {str(e)}")
            
            return {
                'cleaned': cleaned_count,
                'message': f'已清理 {cleaned_count} 个过期文件'
            }
        except Exception as e:
            logger.error(f"清理过期文件失败: {str(e)}")
            return {
                'cleaned': 0,
                'error': str(e)
            }


# 路由处理
@tools_bp.route('/compare')
def compare_page():
    """识别对比页面"""
    return render_template('tools/compare.html')


@tools_bp.route('/compare', methods=['POST'])
def compare_files():
    """处理文件上传和比较请求"""
    try:
        # 检查是否有文件上传
        if 'recognition_file' not in request.files or 'annotation_file' not in request.files:
            return jsonify({
                'success': False,
                'error': '请上传识别结果文件和标注文件'
            }), 400
        
        recognition_file = request.files['recognition_file']
        annotation_file = request.files['annotation_file']
        
        # 检查文件是否为空
        if recognition_file.filename == '' or annotation_file.filename == '':
            return jsonify({
                'success': False,
                'error': '请选择有效的文件'
            }), 400
        
        # 创建CompareService实例
        compare_service = CompareService()
        
        # 执行比较
        result = compare_service.compare_files(recognition_file, annotation_file)
        
        return jsonify(result)
        
    except Exception as e:
        logging.error(f"文件比较处理失败: {e}")
        return jsonify({
            'success': False,
            'error': f'处理失败: {str(e)}'
        }), 500


@tools_bp.route('/compare/batch', methods=['POST'])
def compare_batch_files():
    """处理批量文件上传和比较请求"""
    try:
        recognition_files = request.files.getlist('recognition_files')
        annotation_files = request.files.getlist('annotation_files')

        compare_service = CompareService()
        result = compare_service.compare_batch(recognition_files, annotation_files)
        status_code = 200 if result.get('success') or result.get('items') else 400

        return jsonify(result), status_code

    except Exception as e:
        logging.error(f"批量文件比较处理失败: {e}")
        return jsonify({
            'success': False,
            'error': f'处理失败: {str(e)}'
        }), 500
