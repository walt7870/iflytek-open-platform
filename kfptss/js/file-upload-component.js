/**
 * 统一文件上传组件
 * 支持拖拽和选择文件上传
 */
class FileUploadComponent {
    constructor(options) {
        this.options = {
            containerId: 'fileUploadContainer',
            inputId: 'audioFile',
            accept: 'audio/*,.pcm',
            supportedFormats: 'MP3, WAV, M4A, PCM, FLAC等',
            maxSize: 100 * 1024 * 1024, // 100MB
            showSelectedInfo: true,
            onFileSelect: null,
            onFileRemove: null,
            onError: null,
            ...options
        };
        
        this.selectedFile = null;
        this.init();
    }
    
    init() {
        this.createHTML();
        this.bindEvents();
    }
    
    createHTML() {
        const container = document.getElementById(this.options.containerId);
        if (!container) {
            console.error(`Container with id "${this.options.containerId}" not found`);
            return;
        }
        
        container.innerHTML = `
            <div class="file-upload-wrapper">
                <div class="file-upload-area" id="fileUploadDropArea">
                    <div class="file-upload-content">
                        <div class="file-upload-icon">
                            <i class="fas fa-cloud-upload-alt"></i>
                        </div>
                        <div class="file-upload-text">
                            <p class="upload-main-text">拖拽文件到此处或<span class="upload-link">点击选择文件</span></p>
                            <p class="upload-sub-text">支持的格式：${this.options.supportedFormats}</p>
                        </div>
                    </div>
                    <input type="file" 
                           id="${this.options.inputId}" 
                           accept="${this.options.accept}" 
                           style="display: none;">
                </div>
                <div class="file-selected-info" id="fileSelectedInfo" style="display: none;">
                    <div class="file-info">
                        <div class="file-icon">
                            <i class="fas fa-file-audio"></i>
                        </div>
                        <div class="file-details">
                            <div class="file-name" id="fileName"></div>
                            <div class="file-size" id="fileSize"></div>
                        </div>
                        <button type="button" class="btn-remove-file" id="removeFileBtn">
                            <i class="fas fa-times"></i>
                        </button>
                    </div>
                </div>
            </div>
        `;
        
        this.addStyles();
    }
    
    addStyles() {
        if (document.getElementById('fileUploadStyles')) return;
        
        const style = document.createElement('style');
        style.id = 'fileUploadStyles';
        style.textContent = `
            .file-upload-wrapper {
                margin-bottom: 1rem;
            }
            
            .file-upload-area {
                border: 2px dashed #dee2e6;
                border-radius: 8px;
                padding: 2rem;
                text-align: center;
                background-color: #f8f9fa;
                transition: all 0.3s ease;
                cursor: pointer;
                position: relative;
            }
            
            .file-upload-area:hover {
                border-color: #007bff;
                background-color: #e3f2fd;
            }
            
            .file-upload-area.drag-over {
                border-color: #007bff;
                background-color: #e3f2fd;
                transform: scale(1.02);
            }
            
            .file-upload-content {
                pointer-events: none;
            }
            
            .file-upload-icon {
                font-size: 3rem;
                color: #6c757d;
                margin-bottom: 1rem;
            }
            
            .upload-main-text {
                font-size: 1.1rem;
                color: #495057;
                margin-bottom: 0.5rem;
            }
            
            .upload-link {
                color: #007bff;
                text-decoration: underline;
                cursor: pointer;
            }
            
            .upload-sub-text {
                font-size: 0.9rem;
                color: #6c757d;
                margin: 0;
            }
            
            .file-selected-info {
                border: 1px solid #dee2e6;
                border-radius: 8px;
                padding: 1rem;
                background-color: #f8f9fa;
            }
            
            .file-info {
                display: flex;
                align-items: center;
                gap: 1rem;
            }
            
            .file-icon {
                font-size: 2rem;
                color: #28a745;
            }
            
            .file-details {
                flex: 1;
            }
            
            .file-name {
                font-weight: 500;
                color: #495057;
                margin-bottom: 0.25rem;
            }
            
            .file-size {
                font-size: 0.9rem;
                color: #6c757d;
            }
            
            .btn-remove-file {
                background: none;
                border: none;
                color: #dc3545;
                font-size: 1.2rem;
                cursor: pointer;
                padding: 0.5rem;
                border-radius: 4px;
                transition: background-color 0.2s;
            }
            
            .btn-remove-file:hover {
                background-color: #f5c6cb;
            }
            
            .file-upload-error {
                color: #dc3545;
                font-size: 0.9rem;
                margin-top: 0.5rem;
            }
        `;
        
        document.head.appendChild(style);
    }
    
    bindEvents() {
        const uploadArea = document.getElementById('fileUploadDropArea');
        const fileInput = document.getElementById(this.options.inputId);
        const removeBtn = document.getElementById('removeFileBtn');
        
        if (!uploadArea || !fileInput) return;
        
        // 点击上传区域
        uploadArea.addEventListener('click', () => {
            fileInput.click();
        });
        
        // 文件选择
        fileInput.addEventListener('change', (e) => {
            this.handleFileSelect(e.target.files[0]);
        });
        
        // 拖拽事件
        uploadArea.addEventListener('dragover', (e) => {
            e.preventDefault();
            uploadArea.classList.add('drag-over');
        });
        
        uploadArea.addEventListener('dragleave', (e) => {
            e.preventDefault();
            uploadArea.classList.remove('drag-over');
        });
        
        uploadArea.addEventListener('drop', (e) => {
            e.preventDefault();
            uploadArea.classList.remove('drag-over');
            
            const files = e.dataTransfer.files;
            if (files.length > 0) {
                this.handleFileSelect(files[0]);
            }
        });
        
        // 移除文件
        if (removeBtn) {
            removeBtn.addEventListener('click', (e) => {
                e.stopPropagation();
                this.removeFile();
            });
        }
    }
    
    handleFileSelect(file) {
        if (!file) return;
        
        // 验证文件类型
        if (!this.validateFileType(file)) {
            this.showError('不支持的文件格式，请选择音频文件');
            return;
        }
        
        // 验证文件大小
        if (!this.validateFileSize(file)) {
            this.showError(`文件大小超过限制（${this.formatFileSize(this.options.maxSize)}）`);
            return;
        }
        
        this.selectedFile = file;
        this.showSelectedFile(file);
        
        // 触发回调
        if (this.options.onFileSelect) {
            this.options.onFileSelect(file);
        }
    }
    
    validateFileType(file) {
        const audioTypes = [
            'audio/mpeg', 'audio/mp3', 'audio/wav', 'audio/wave', 
            'audio/x-wav', 'audio/mp4', 'audio/m4a', 'audio/flac',
            'audio/x-flac', 'application/octet-stream'
        ];
        
        // 检查MIME类型
        if (audioTypes.includes(file.type)) {
            return true;
        }
        
        // 检查文件扩展名
        const fileName = file.name.toLowerCase();
        const audioExtensions = ['.mp3', '.wav', '.m4a', '.flac', '.pcm', '.aac', '.ogg'];
        return audioExtensions.some(ext => fileName.endsWith(ext));
    }
    
    validateFileSize(file) {
        return file.size <= this.options.maxSize;
    }
    
    showSelectedFile(file) {
        const uploadArea = document.getElementById('fileUploadDropArea');
        const selectedInfo = document.getElementById('fileSelectedInfo');
        const fileName = document.getElementById('fileName');
        const fileSize = document.getElementById('fileSize');
        
        if (uploadArea && selectedInfo && fileName && fileSize) {
            uploadArea.style.display = 'none';
            if (this.options.showSelectedInfo) {
                selectedInfo.style.display = 'block';
                fileName.textContent = file.name;
                fileSize.textContent = this.formatFileSize(file.size);
            } else {
                // 隐藏选中文件信息，由外部预览组件负责展示
                selectedInfo.style.display = 'none';
            }
        }
        
        this.clearError();
    }
    
    removeFile() {
        this.selectedFile = null;
        
        const uploadArea = document.getElementById('fileUploadDropArea');
        const selectedInfo = document.getElementById('fileSelectedInfo');
        const fileInput = document.getElementById(this.options.inputId);
        
        if (uploadArea && selectedInfo) {
            uploadArea.style.display = 'block';
            selectedInfo.style.display = 'none';
        }
        
        if (fileInput) {
            fileInput.value = '';
        }
        
        this.clearError();
        
        // 触发回调
        if (this.options.onFileRemove) {
            this.options.onFileRemove();
        }
    }
    
    showError(message) {
        this.clearError();
        
        const wrapper = document.querySelector('.file-upload-wrapper');
        if (wrapper) {
            const errorDiv = document.createElement('div');
            errorDiv.className = 'file-upload-error';
            errorDiv.textContent = message;
            wrapper.appendChild(errorDiv);
        }
        
        // 触发错误回调
        if (this.options.onError) {
            this.options.onError(message);
        }
    }
    
    clearError() {
        const errorDiv = document.querySelector('.file-upload-error');
        if (errorDiv) {
            errorDiv.remove();
        }
    }
    
    formatFileSize(bytes) {
        if (bytes === 0) return '0 Bytes';
        
        const k = 1024;
        const sizes = ['Bytes', 'KB', 'MB', 'GB'];
        const i = Math.floor(Math.log(bytes) / Math.log(k));
        
        return parseFloat((bytes / Math.pow(k, i)).toFixed(2)) + ' ' + sizes[i];
    }
    
    getSelectedFile() {
        return this.selectedFile;
    }
    
    reset() {
        this.removeFile();
    }
    
    setFile(file) {
        this.handleFileSelect(file);
    }
}

// 导出组件
window.FileUploadComponent = FileUploadComponent;