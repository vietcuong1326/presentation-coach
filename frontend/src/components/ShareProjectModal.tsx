import { useEffect, useState } from 'react'
import { Share2, Trash2, X, Loader2, Mail, AlertCircle } from 'lucide-react'
import { api, ProjectShareData } from '../api/client'

interface ShareProjectModalProps {
  isOpen: boolean
  onClose: () => void
  projectId: string
  projectTitle: string
  token: string
}

export function ShareProjectModal({
  isOpen,
  onClose,
  projectId,
  projectTitle,
  token,
}: ShareProjectModalProps) {
  const [email, setEmail] = useState('')
  const [shares, setShares] = useState<ProjectShareData[]>([])
  const [loading, setLoading] = useState(false)
  const [submitting, setSubmitting] = useState(false)
  const [revokingId, setRevokingId] = useState<string | null>(null)
  const [error, setError] = useState('')
  const [successMsg, setSuccessMsg] = useState('')

  const loadShares = async () => {
    setLoading(true)
    setError('')
    try {
      const data = await api.listProjectShares(token, projectId)
      setShares(data)
    } catch (err: any) {
      setError(err.message || 'Không thể tải danh sách chia sẻ.')
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => {
    if (isOpen && token && projectId) {
      loadShares()
      setEmail('')
      setSuccessMsg('')
    }
  }, [isOpen, token, projectId])

  if (!isOpen) return null

  const handleShare = async (e: React.FormEvent) => {
    e.preventDefault()
    const trimmed = email.trim()
    if (!trimmed) return

    setSubmitting(true)
    setError('')
    setSuccessMsg('')
    try {
      const created = await api.shareProject(token, projectId, trimmed)
      setShares((prev) => [created, ...prev])
      setEmail('')
      setSuccessMsg(`Đã chia sẻ quyền chỉ xem cho ${created.shared_with_email}`)
    } catch (err: any) {
      setError(err.message || 'Không thể chia sẻ dự án.')
    } finally {
      setSubmitting(false)
    }
  }

  const handleRevoke = async (shareId: string) => {
    setRevokingId(shareId)
    setError('')
    setSuccessMsg('')
    try {
      await api.revokeProjectShare(token, projectId, shareId)
      setShares((prev) => prev.filter((s) => s.id !== shareId))
    } catch (err: any) {
      setError(err.message || 'Không thể thu hồi quyền chia sẻ.')
    } finally {
      setRevokingId(null)
    }
  }

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/50 backdrop-blur-xs p-4">
      <div className="bg-white rounded-2xl border border-slate-200 shadow-xl w-full max-w-md overflow-hidden">
        <div className="flex items-center justify-between px-5 py-4 border-b border-slate-100">
          <div className="flex items-center gap-2">
            <Share2 className="w-4 h-4 text-blue-600" />
            <h2 className="text-base font-semibold text-slate-900">Chia sẻ dự án</h2>
          </div>
          <button
            onClick={onClose}
            className="p-1 text-slate-400 hover:text-slate-600 rounded-lg transition"
            aria-label="Đóng"
          >
            <X className="w-4 h-4" />
          </button>
        </div>

        <div className="p-5 space-y-4">
          <p className="text-xs text-slate-500">
            Dự án: <span className="font-semibold text-slate-700">{projectTitle}</span>
            <br />
            Người được chia sẻ chỉ có quyền <strong>xem</strong> (không thể chỉnh sửa hoặc xóa).
          </p>

          <form onSubmit={handleShare} className="flex gap-2">
            <div className="relative flex-1">
              <Mail className="w-4 h-4 text-slate-400 absolute left-3 top-1/2 -translate-y-1/2" />
              <input
                type="email"
                required
                value={email}
                onChange={(e) => setEmail(e.target.value)}
                placeholder="Nhập Gmail người nhận..."
                className="w-full pl-9 pr-3 py-2 text-sm border border-slate-200 rounded-lg focus:outline-none focus:ring-2 focus:ring-blue-500 focus:border-transparent"
              />
            </div>
            <button
              type="submit"
              disabled={submitting || !email.trim()}
              className="px-4 py-2 bg-blue-600 text-white text-sm font-medium rounded-lg hover:bg-blue-700 disabled:opacity-50 transition flex items-center gap-1.5"
            >
              {submitting ? <Loader2 className="w-4 h-4 animate-spin" /> : 'Share'}
            </button>
          </form>

          {error && (
            <div className="flex items-start gap-2 p-3 rounded-lg bg-rose-50 border border-rose-200 text-xs text-rose-700">
              <AlertCircle className="w-4 h-4 shrink-0 mt-0.5" />
              <span>{error}</span>
            </div>
          )}

          {successMsg && (
            <div className="p-3 rounded-lg bg-emerald-50 border border-emerald-200 text-xs text-emerald-700">
              {successMsg}
            </div>
          )}

          <div className="space-y-2 pt-2 border-t border-slate-100">
            <h3 className="text-xs font-semibold text-slate-600 uppercase tracking-wider">
              Đã chia sẻ ({shares.length})
            </h3>
            {loading ? (
              <div className="py-4 text-center text-xs text-slate-400">Đang tải...</div>
            ) : shares.length === 0 ? (
              <div className="py-4 text-center text-xs text-slate-400">
                Chưa chia sẻ với ai.
              </div>
            ) : (
              <ul className="divide-y divide-slate-100 max-h-48 overflow-y-auto">
                {shares.map((s) => (
                  <li key={s.id} className="py-2.5 flex items-center justify-between gap-2">
                    <div className="min-w-0">
                      <p className="text-sm font-medium text-slate-800 truncate">
                        {s.shared_with_email}
                      </p>
                      <p className="text-[11px] text-slate-400">Chỉ xem</p>
                    </div>
                    <button
                      onClick={() => handleRevoke(s.id)}
                      disabled={revokingId === s.id}
                      className="p-1.5 text-slate-400 hover:text-rose-600 hover:bg-rose-50 rounded-lg transition disabled:opacity-50"
                      title="Thu hồi quyền chia sẻ"
                    >
                      {revokingId === s.id ? (
                        <Loader2 className="w-4 h-4 animate-spin" />
                      ) : (
                        <Trash2 className="w-4 h-4" />
                      )}
                    </button>
                  </li>
                ))}
              </ul>
            )}
          </div>
        </div>
      </div>
    </div>
  )
}

