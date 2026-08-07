/**
 * 音频预览组件
 * 支持文件信息显示、播放控制和删除功能
 * 可在多个模块中复用
 */
class AudioPreviewComponent {
    constructor(containerId, options = {}) {
        this.container = document.getElementById(containerId);
        this.options = {
            showDeleteButton: true,
            showPlayButton: true,
            showFileInfo: true,
            onDelete: null,
            onPlay: null,
            onPause: null,
            ...options
        };
        
        this.currentFile = null;
        this.audioElement = null;
        this.audioBlobUrl = null; // 支持为原始PCM生成可播放的WAV预览
        this.isPlaying = false;
        
        this.init();
    }
    
    init() {
        if (!this.container) {
            console.error('Audio preview container not found');
            return;
        }
        
        this.container.className = 'audio-preview-component';
        this.hide();
    }
    
    setFile(file) {
        this.currentFile = file;
        // 对于原始PCM，先构建WAV封装用于浏览器播放
        const isPcm = file && typeof file.name === 'string' && file.name.toLowerCase().endsWith('.pcm');
        if (isPcm) {
            this.preparePcmPreview(file).then(() => {
                this.render();
                this.show();
            }).catch(() => {
                // 失败则回退为不可播放，但仍然展示文件信息
                this.render();
                this.show();
            });
        } else {
            // 普通音频直接渲染
            if (this.audioBlobUrl) {
                try { URL.revokeObjectURL(this.audioBlobUrl); } catch (e) {}
                this.audioBlobUrl = null;
            }
            this.render();
            this.show();
        }
    }
    
    clearFile() {
        this.currentFile = null;
        this.stopAudio();
        this.hide();
        
        if (this.options.onDelete) {
            this.options.onDelete();
        }
    }
    
    render() {
        if (!this.currentFile) {
            this.container.innerHTML = '';
            return;
        }
        
        const fileSize = this.formatFileSize(this.currentFile.size);
        const fileName = this.currentFile.name;
        const fileType = this.currentFile.type || '未知格式';
        
        this.container.innerHTML = `
            <div class="audio-preview-card">
                <div class="audio-preview-header">
                    <div class="file-icon">
                        <i class="fas fa-file-audio"></i>
                    </div>
                    <div class="file-info">
                        <div class="file-name" title="${fileName}">${fileName}</div>
                        <div class="file-details">
                            <span class="file-size">${fileSize}</span>
                            <span class="file-type">${fileType}</span>
                        </div>
                    </div>
                    ${this.options.showDeleteButton ? `
                        <button class="btn-delete" title="删除文件">
                            <i class="fas fa-times"></i>
                        </button>
                    ` : ''}
                </div>
                
                ${this.options.showPlayButton ? `
                    <div class="audio-controls">
                        <button class="btn-play" title="播放/暂停">
                            <i class="fas fa-play"></i>
                        </button>
                        <div class="audio-progress">
                            <div class="progress-bar">
                                <div class="progress-fill"></div>
                            </div>
                            <div class="time-display">
                                <span class="current-time">0:00</span>
                                <span class="total-time">0:00</span>
                            </div>
                        </div>
                    </div>
                ` : ''}
            </div>
        `;
        
        this.bindEvents();
        this.createAudioElement();
    }
    
    bindEvents() {
        // 删除按钮事件
        const deleteBtn = this.container.querySelector('.btn-delete');
        if (deleteBtn) {
            deleteBtn.addEventListener('click', () => {
                this.clearFile();
            });
        }
        
        // 播放按钮事件
        const playBtn = this.container.querySelector('.btn-play');
        if (playBtn) {
            playBtn.addEventListener('click', () => {
                this.togglePlay();
            });
        }
    }
    
    createAudioElement() {
        if (this.audioElement) {
            this.audioElement.remove();
        }
        
        this.audioElement = document.createElement('audio');
        // 若为PCM已生成WAV预览，则优先使用audioBlobUrl
        if (this.audioBlobUrl) {
            this.audioElement.src = this.audioBlobUrl;
        } else {
            this.audioElement.src = URL.createObjectURL(this.currentFile);
        }
        this.audioElement.preload = 'metadata';
        
        // 音频事件监听
        this.audioElement.addEventListener('loadedmetadata', () => {
            this.updateTotalTime();
        });
        
        this.audioElement.addEventListener('timeupdate', () => {
            this.updateProgress();
        });
        
        this.audioElement.addEventListener('ended', () => {
            this.onAudioEnded();
        });
        
        this.audioElement.addEventListener('error', (e) => {
            console.error('音频加载失败:', e);
            this.showError('音频文件加载失败');
        });
    }

    async preparePcmPreview(file) {
        // 假设PCM为16kHz、16-bit、单声道，小端
        const targetSampleRate = 16000;
        const numChannels = 1;
        const bitsPerSample = 16;
        const bytesPerSample = bitsPerSample / 8;
        const reader = new FileReader();
        const arrayBuffer = await new Promise((resolve, reject) => {
            reader.onload = () => resolve(reader.result);
            reader.onerror = reject;
            reader.readAsArrayBuffer(file);
        });
        const pcmData = new Uint8Array(arrayBuffer);
        const dataSize = pcmData.byteLength;
        // 构建WAV头（RIFF）
        const headerSize = 44;
        const totalSize = headerSize + dataSize;
        const wavBuffer = new ArrayBuffer(totalSize);
        const view = new DataView(wavBuffer);
        let offset = 0;
        const writeString = (str) => {
            for (let i = 0; i < str.length; i++) {
                view.setUint8(offset + i, str.charCodeAt(i));
            }
            offset += str.length;
        };
        // RIFF chunk descriptor
        writeString('RIFF');
        view.setUint32(offset, totalSize - 8, true); offset += 4;
        writeString('WAVE');
        // fmt sub-chunk
        writeString('fmt ');
        view.setUint32(offset, 16, true); offset += 4; // Subchunk1Size for PCM
        view.setUint16(offset, 1, true); offset += 2; // PCM format
        view.setUint16(offset, numChannels, true); offset += 2;
        view.setUint32(offset, targetSampleRate, true); offset += 4;
        const byteRate = targetSampleRate * numChannels * bytesPerSample;
        view.setUint32(offset, byteRate, true); offset += 4;
        const blockAlign = numChannels * bytesPerSample;
        view.setUint16(offset, blockAlign, true); offset += 2;
        view.setUint16(offset, bitsPerSample, true); offset += 2;
        // data sub-chunk
        writeString('data');
        view.setUint32(offset, dataSize, true); offset += 4;
        // PCM data
        new Uint8Array(wavBuffer, headerSize).set(pcmData);
        // 生成可播放的blob URL
        const wavBlob = new Blob([wavBuffer], { type: 'audio/wav' });
        if (this.audioBlobUrl) {
            try { URL.revokeObjectURL(this.audioBlobUrl); } catch (e) {}
        }
        this.audioBlobUrl = URL.createObjectURL(wavBlob);
    }
    
    togglePlay() {
        if (!this.audioElement) return;
        
        if (this.isPlaying) {
            this.pauseAudio();
        } else {
            this.playAudio();
        }
    }
    
    playAudio() {
        if (!this.audioElement) return;
        
        this.audioElement.play().then(() => {
            this.isPlaying = true;
            this.updatePlayButton();
            
            if (this.options.onPlay) {
                this.options.onPlay(this.currentFile);
            }
        }).catch(error => {
            console.error('播放失败:', error);
            this.showError('播放失败');
        });
    }
    
    pauseAudio() {
        if (!this.audioElement) return;
        
        this.audioElement.pause();
        this.isPlaying = false;
        this.updatePlayButton();
        
        if (this.options.onPause) {
            this.options.onPause(this.currentFile);
        }
    }
    
    stopAudio() {
        if (!this.audioElement) return;
        
        this.audioElement.pause();
        this.audioElement.currentTime = 0;
        this.isPlaying = false;
        this.updatePlayButton();
        this.updateProgress();
    }
    
    onAudioEnded() {
        this.isPlaying = false;
        this.updatePlayButton();
        this.audioElement.currentTime = 0;
        this.updateProgress();
    }
    
    updatePlayButton() {
        const playBtn = this.container.querySelector('.btn-play i');
        if (playBtn) {
            playBtn.className = this.isPlaying ? 'fas fa-pause' : 'fas fa-play';
        }
    }
    
    updateProgress() {
        if (!this.audioElement) return;
        
        const currentTime = this.audioElement.currentTime;
        const duration = this.audioElement.duration || 0;
        const progress = duration > 0 ? (currentTime / duration) * 100 : 0;
        
        const progressFill = this.container.querySelector('.progress-fill');
        const currentTimeSpan = this.container.querySelector('.current-time');
        
        if (progressFill) {
            progressFill.style.width = `${progress}%`;
        }
        
        if (currentTimeSpan) {
            currentTimeSpan.textContent = this.formatTime(currentTime);
        }
    }
    
    updateTotalTime() {
        if (!this.audioElement) return;
        
        const totalTimeSpan = this.container.querySelector('.total-time');
        if (totalTimeSpan) {
            totalTimeSpan.textContent = this.formatTime(this.audioElement.duration || 0);
        }
    }
    
    formatTime(seconds) {
        const minutes = Math.floor(seconds / 60);
        const remainingSeconds = Math.floor(seconds % 60);
        return `${minutes}:${remainingSeconds.toString().padStart(2, '0')}`;
    }
    
    formatFileSize(bytes) {
        if (bytes === 0) return '0 B';
        
        const k = 1024;
        const sizes = ['B', 'KB', 'MB', 'GB'];
        const i = Math.floor(Math.log(bytes) / Math.log(k));
        
        return parseFloat((bytes / Math.pow(k, i)).toFixed(2)) + ' ' + sizes[i];
    }
    
    showError(message) {
        const errorDiv = document.createElement('div');
        errorDiv.className = 'audio-preview-error';
        errorDiv.innerHTML = `
            <i class="fas fa-exclamation-triangle"></i>
            <span>${message}</span>
        `;
        
        this.container.appendChild(errorDiv);
        
        setTimeout(() => {
            errorDiv.remove();
        }, 3000);
    }
    
    show() {
        this.container.style.display = 'block';
    }
    
    hide() {
        this.container.style.display = 'none';
    }
    
    getFile() {
        return this.currentFile;
    }
    
    isFileLoaded() {
        return this.currentFile !== null;
    }
    
    destroy() {
        this.stopAudio();
        if (this.audioElement) {
            try { URL.revokeObjectURL(this.audioElement.src); } catch (e) {}
            this.audioElement.remove();
        }
        if (this.audioBlobUrl) {
            try { URL.revokeObjectURL(this.audioBlobUrl); } catch (e) {}
            this.audioBlobUrl = null;
        }
        this.container.innerHTML = '';
        this.currentFile = null;
    }
}

// 导出组件
if (typeof module !== 'undefined' && module.exports) {
    module.exports = AudioPreviewComponent;
} else if (typeof window !== 'undefined') {
    window.AudioPreviewComponent = AudioPreviewComponent;
}