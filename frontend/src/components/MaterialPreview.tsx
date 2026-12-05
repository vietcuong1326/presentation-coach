import { useState } from 'react'
import { api, SlideContent, UploadedFileResponse } from '../api/client'
import { Eye, Download, Loader2, ExternalLink, FileText, Video, Volume2 } from 'lucide-react'

interface MaterialPreviewProps {
  file: UploadedFileResponse
  token: string | null
  compact?: boolean
}

export function MaterialPreview({ file, token, compact = false }: MaterialPreviewProps) {
  const [showPreview, setShowPreview] = useState(false)
  const [slides, setSlides] = useState<SlideContent[] | undefined>(file.extracted_slides)
  const [loadingSlides, setLoadingSlides] = useState(false)
  const [slideLoadError, setSlideLoadError] = useState('')

  const ext = file.original_filename.split('.').pop()?.toLowerCase()
  const isPdf = file.file_role === 'SLIDES' && ext === 'pdf'
  const isPptx = file.file_role === 'SLIDES' && ext === 'pptx'
  const isVideo = file.file_role === 'VIDEO'
  const isAudio = file.file_role === 'AUDIO'

  const handleToggleSlidePreview = async () => {
    const next = !showPreview
    setShowPreview(next)
    if (next && file.file_role === 'SLIDES' && !slides && token) {
      setLoadingSlides(true)
      setSlideLoadError('')
      try {
        const fetched = await api.getFileSlidesPreview(token, file.project_id, file.id)
        setSlides(fetched)
      } catch (err: any) {
        setSlideLoadError(err.message || 'Failed to load slide content')
      } finally {
        setLoadingSlides(false)
      }
    }
  }

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="min-w-0 flex items-center gap-2">
          {isVideo ? (
            <Video className="w-4 h-4 text-purple-600 shrink-0" />
          ) : isAudio ? (
            <Volume2 className="w-4 h-4 text-purple-600 shrink-0" />
          ) : (
            <FileText className="w-4 h-4 text-blue-600 shrink-0" />
          )}
          <div className="min-w-0">
            <p className="text-sm font-semibold text-slate-800 truncate">{file.original_filename}</p>
            <p className="text-xs text-slate-400">
              {(file.size_bytes / (1024 * 1024)).toFixed(2)} MB · {file.file_role}
              {slides ? ` · ${slides.length} slides` : ''}
            </p>
          </div>
        </div>

        <div className="flex items-center gap-3 shrink-0">
          {(file.file_role === 'SLIDES' || ((isVideo || isAudio) && file.preview_url)) && (
            <button
              type="button"
              onClick={
                file.file_role === 'SLIDES'
                  ? handleToggleSlidePreview
                  : () => setShowPreview((prev) => !prev)
              }
              className="inline-flex items-center gap-1 text-xs text-blue-600 font-medium hover:underline"
            >
              <Eye className="w-3.5 h-3.5" />
              {showPreview ? 'Hide' : isVideo ? 'Watch' : isAudio ? 'Listen' : 'Preview'}
            </button>
          )}

          {file.preview_url && (
            <a
              href={file.preview_url}
              target="_blank"
              rel="noopener noreferrer"
              download={file.original_filename}
              className="inline-flex items-center gap-1 text-xs text-slate-600 font-medium hover:text-slate-900 hover:underline"
            >
              {isPdf ? <ExternalLink className="w-3.5 h-3.5" /> : <Download className="w-3.5 h-3.5" />}
              {isPdf ? 'Open' : 'Download'}
            </a>
          )}
        </div>
      </div>

      {showPreview && (
        <div className="pt-2 border-t border-slate-200 space-y-3">
          {isVideo && file.preview_url && (
            <video
              controls
              preload="metadata"
              src={file.preview_url}
              className={`w-full rounded-xl bg-black ${compact ? 'max-h-64' : 'max-h-96'}`}
            />
          )}

          {isAudio && file.preview_url && (
            <audio controls preload="metadata" src={file.preview_url} className="w-full" />
          )}

          {isPdf && file.preview_url && (
            <iframe
              src={file.preview_url}
              title={file.original_filename}
              className={`w-full rounded-xl border border-slate-200 bg-white ${compact ? 'h-64' : 'h-96'}`}
            />
          )}

          {isPptx && (
            <p className="text-[11px] text-slate-500">
              Showing extracted slide text. Use Download above to open the original .pptx file.
            </p>
          )}

          {file.file_role === 'SLIDES' && (
            <>
              {loadingSlides && (
                <div className="flex items-center gap-2 text-xs text-slate-500 py-2">
                  <Loader2 className="w-4 h-4 animate-spin text-blue-600" />
                  Loading slide text...
                </div>
              )}

              {slideLoadError && (
                <p className="text-xs text-rose-600">{slideLoadError}</p>
              )}

              {slides && slides.length > 0 && (
                <div className="max-h-56 overflow-y-auto space-y-2 text-xs">
                  {slides.map((s) => (
                    <div key={s.page_number} className="p-2.5 bg-white rounded-lg border border-slate-100">
                      <span className="font-semibold text-slate-700">Slide {s.page_number}</span>
                      <p className="text-slate-600 mt-0.5 whitespace-pre-wrap">{s.text || '(No text)'}</p>
                    </div>
                  ))}
                </div>
              )}
            </>
          )}
        </div>
      )}
    </div>
  )
}

