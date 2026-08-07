#!/usr/bin/env bash
set -e

# =====================
# 基础配置
# =====================
IMAGE_NAME="speech_service"
IMAGE_TAG="latest"
DOCKERFILE="Dockerfile"
CONTEXT="."

# =====================
# 默认平台（x86）
# =====================
PLATFORM="linux/amd64"

# =====================
# 参数解析
# =====================
while [[ $# -gt 0 ]]; do
  case "$1" in
    --platform)
      PLATFORM="$2"
      shift 2
      ;;
    --tag)
      IMAGE_TAG="$2"
      shift 2
      ;;
    *)
      echo "❌ Unknown option: $1"
      echo "Usage: ./build.sh [--platform linux/amd64|linux/arm64] [--tag tag]"
      exit 1
      ;;
  esac
done

# =====================
# 平台校验 + 后缀映射
# =====================
case "$PLATFORM" in
  linux/amd64)
    PLATFORM_SUFFIX="amd64"
    ;;
  linux/arm64)
    PLATFORM_SUFFIX="arm64"
    ;;
  *)
    echo "❌ Unsupported platform: $PLATFORM"
    exit 1
    ;;
esac

FINAL_TAG="${IMAGE_TAG}-${PLATFORM_SUFFIX}"

echo "🚀 Building Docker image"
echo "  Image   : ${IMAGE_NAME}:${FINAL_TAG}"
echo "  Platform: ${PLATFORM}"

# =====================
# 构建
# =====================
docker buildx build \
  --platform "${PLATFORM}" \
  -f "${DOCKERFILE}" \
  -t "${IMAGE_NAME}:${FINAL_TAG}" \
  --load \
  "${CONTEXT}"

echo "✅ Build finished: ${IMAGE_NAME}:${FINAL_TAG}"
