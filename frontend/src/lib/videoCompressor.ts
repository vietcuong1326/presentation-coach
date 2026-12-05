import { FFmpeg } from '@ffmpeg/ffmpeg'
import { fetchFile, toBlobURL } from '@ffmpeg/util'

const MB = 1024 * 1024
export const COMPRESSION_THRESHOLD_BYTES = 15 * MB
export const MAX_UPLOAD_BYTES = 50 * MB
export const MAX_RAW_VIDEO_BYTES = 500 * MB

const CORE_VERSION = '0.12.6'
const CORE_CDN_BASES = [
  `https://cdn.jsdelivr.net/npm/@ffmpeg/core@${CORE_VERSION}/dist/esm`,
  `https://unpkg.com/@ffmpeg/core@${CORE_VERSION}/dist/esm`,
]

let ffmpegInstance: FFmpeg | null = null
let loadPromise: Promise<FFmpeg> | null = null

async function fetchCoreAssetWithTimeout(url: string, mimeType: string, timeoutMs = 45000): Promise<string> {
  const controller = new AbortController()
  const timer = setTimeout(() => controller.abort(), timeoutMs)
  try {
    const resp = await fetch(url, { signal: controller.signal })
    if (!resp.ok) {
      throw new Error(`HTTP ${resp.status} fetching ${url}`)
    }
    const blob = await resp.blob()
    return URL.createObjectURL(new Blob([blob], { type: mimeType }))
  } finally {
    clearTimeout(timer)
  }
}

async function getFFmpeg(): Promise<FFmpeg> {
  if (ffmpegInstance && ffmpegInstance.loaded) {
    return ffmpegInstance
  }
  if (!loadPromise) {
    loadPromise = (async () => {
      const ffmpeg = new FFmpeg()
      let lastErr: unknown = null
      for (const base of CORE_CDN_BASES) {
        try {
          const [coreURL, wasmURL] = await Promise.all([
            fetchCoreAssetWithTimeout(`${base}/ffmpeg-core.js`, 'text/javascript'),
            fetchCoreAssetWithTimeout(`${base}/ffmpeg-core.wasm`, 'application/wasm'),
          ])
          await ffmpeg.load({ coreURL, wasmURL })
          ffmpegInstance = ffmpeg
          return ffmpeg
        } catch (err) {
          lastErr = err
          // Fallback to next CDN or toBlobURL
          try {
            await ffmpeg.load({
              coreURL: await toBlobURL(`${base}/ffmpeg-core.js`, 'text/javascript'),
              wasmURL: await toBlobURL(`${base}/ffmpeg-core.wasm`, 'application/wasm'),
            })
            ffmpegInstance = ffmpeg
            return ffmpeg
          } catch (innerErr) {
            lastErr = innerErr
          }
        }
      }
      throw new Error(
        `Failed to load browser video compressor: ${lastErr instanceof Error ? lastErr.message : String(lastErr)}`
      )
    })().catch((err) => {
      loadPromise = null
      throw err
    })
  }
  return loadPromise
}

export type CompressionStage = 'loading' | 'compressing'

export interface CompressionResult {
  file: File
  wasCompressed: boolean
}

/**
 * Compresses MP4 video in-browser when it exceeds 15MB so uploads stay fast
 * and well below Supabase Free tier's 50MB limit while keeping clear audio + 360p/5fps visual cues.
 * If browser compression fails for a file already <= 50MB, safely falls back to the original file.
 */
export async function compressVideoIfNeeded(
  file: File,
  onProgress?: (percent: number) => void,
  onStage?: (stage: CompressionStage) => void
): Promise<CompressionResult> {
  if (file.size > MAX_RAW_VIDEO_BYTES) {
    throw new Error('Video is too large for browser compression (max 500MB raw input).')
  }

  if (file.size <= COMPRESSION_THRESHOLD_BYTES) {
    return { file, wasCompressed: false }
  }

  let ffmpeg: FFmpeg
  try {
    onStage?.('loading')
    ffmpeg = await getFFmpeg()
  } catch (err) {
    if (file.size <= MAX_UPLOAD_BYTES) {
      return { file, wasCompressed: false }
    }
    throw err
  }
  onStage?.('compressing')

  const inputName = 'input.mp4'
  const outputName = 'compressed.mp4'

  const progressHandler = ({ progress }: { progress: number }) => {
    if (onProgress && Number.isFinite(progress)) {
      const pct = Math.min(99, Math.max(0, Math.round(progress * 100)))
      onProgress(pct)
    }
  }

  ffmpeg.on('progress', progressHandler)

  try {
    await ffmpeg.writeFile(inputName, await fetchFile(file))

    // 360p @ 5fps + 64kbps AAC encodes ~5x faster in single-threaded WASM
    // while preserving clear audio and 640px keyframes for AI evaluation.
    const exitCode = await ffmpeg.exec([
      '-i', inputName,
      '-vf', "scale='min(640,iw)':-2,fps=5",
      '-c:v', 'libx264',
      '-preset', 'ultrafast',
      '-b:v', '250k',
      '-maxrate', '320k',
      '-bufsize', '640k',
      '-c:a', 'aac',
      '-b:a', '64k',
      '-movflags', '+faststart',
      outputName,
    ])

    if (exitCode !== 0) {
      throw new Error('Browser video compression failed. Please try a shorter or lower-resolution MP4.')
    }

    const data = await ffmpeg.readFile(outputName)
    const bytes = data instanceof Uint8Array ? new Uint8Array(data) : new TextEncoder().encode(String(data))
    const blob = new Blob([bytes], { type: 'video/mp4' })

    if (blob.size > MAX_UPLOAD_BYTES) {
      const sizeMb = (blob.size / MB).toFixed(1)
      throw new Error(
        `Compressed video is still ${sizeMb}MB (exceeds 50MB limit). Please trim or lower resolution before uploading.`
      )
    }

    onProgress?.(100)
    const baseName = file.name.replace(/\.[^.]+$/, '')
    const compressedFile = new File([blob], `${baseName}_compressed.mp4`, {
      type: 'video/mp4',
      lastModified: Date.now(),
    })
    return { file: compressedFile, wasCompressed: true }
  } catch (err) {
    if (file.size <= MAX_UPLOAD_BYTES) {
      return { file, wasCompressed: false }
    }
    throw err
  } finally {
    ffmpeg.off('progress', progressHandler)
    await ffmpeg.deleteFile(inputName).catch(() => undefined)
    await ffmpeg.deleteFile(outputName).catch(() => undefined)
  }
}
