import { useEffect, useRef, useState } from 'react'
import { ApiError, getDriveImport, getLatestDriveImport, listDriveFiles, startDriveImport, type DriveImportJob, type DriveListing } from './libraryApi'

const jobStorageKey = 'slide-library-drive-import'
function savedJobId() {
  try { return localStorage.getItem(jobStorageKey) } catch { return null }
}
function saveJobId(id: string | null) {
  try {
    if (id) localStorage.setItem(jobStorageKey, id)
    else localStorage.removeItem(jobStorageKey)
  } catch { /* Importing still works when browser storage is unavailable. */ }
}

export function DrivePicker({ disabled, onRegistered }: {
  disabled: boolean
  onRegistered: () => void
}) {
  const [folderId, setFolderId] = useState<string>()
  const [pageToken, setPageToken] = useState<string>()
  const [listing, setListing] = useState<DriveListing | null>(null)
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(true)
  const [retry, setRetry] = useState(0)
  const [includeSubfolders, setIncludeSubfolders] = useState(true)
  const [jobId, setJobId] = useState<string | null>(savedJobId)
  const [job, setJob] = useState<DriveImportJob | null>(null)
  const [starting, setStarting] = useState(false)
  const [jobError, setJobError] = useState('')
  const [pollRetry, setPollRetry] = useState(0)
  const requestId = useRef(crypto.randomUUID())
  const startController = useRef<AbortController | null>(null)
  const notified = useRef<string | null>(null)
  const registeredRef = useRef(onRegistered)
  useEffect(() => { registeredRef.current = onRegistered }, [onRegistered])
  useEffect(() => () => startController.current?.abort(), [])

  useEffect(() => {
    if (savedJobId()) return
    const controller = new AbortController()
    getLatestDriveImport(controller.signal).then((latest) => {
      if (latest && !controller.signal.aborted) setJobId((current) => current ?? latest.id)
    }).catch(() => { /* Folder loading provides connection errors. */ })
    return () => controller.abort()
  }, [])

  useEffect(() => {
    const controller = new AbortController()
    listDriveFiles(folderId, pageToken, controller.signal).then(setListing).catch((cause) => {
      if (!controller.signal.aborted) setError(cause instanceof Error ? cause.message : 'Driveを取得できませんでした。')
    }).finally(() => { if (!controller.signal.aborted) setLoading(false) })
    return () => controller.abort()
  }, [folderId, pageToken, retry])

  useEffect(() => {
    if (!jobId) return
    const controller = new AbortController()
    let timer: ReturnType<typeof setTimeout> | undefined
    const poll = async () => {
      try {
        const result = await getDriveImport(jobId, controller.signal)
        if (controller.signal.aborted) return
        setJob(result)
        saveJobId(result.id)
        setJobError('')
        if (result.status === 'pending' || result.status === 'running') {
          timer = setTimeout(poll, 2000)
        } else if (notified.current !== result.id) {
          notified.current = result.id
          registeredRef.current()
        }
        if (result.status === 'completed' || result.status === 'failed') {
          timer = setTimeout(async () => {
            try {
              const latest = await getLatestDriveImport(controller.signal)
              if (controller.signal.aborted) return
              if (latest && latest.id !== jobId) { setJob(null); setJobId(latest.id) }
              else void poll()
            } catch { if (!controller.signal.aborted) void poll() }
          }, 5000)
        }
      } catch (cause) {
        if (controller.signal.aborted) return
        if (cause instanceof ApiError && cause.status === 404) {
          saveJobId(null); setJobId(null); setJob(null)
        }
        setJobError(cause instanceof Error ? cause.message : '進捗を取得できませんでした。')
      }
    }
    void poll()
    return () => { controller.abort(); clearTimeout(timer) }
  }, [jobId, pollRetry])

  const active = starting || Boolean(jobId && (!job || job.status === 'pending' || job.status === 'running'))
  const locked = disabled || active
  const startLoading = () => { setLoading(true); setError('') }
  const openFolder = (id: string) => {
    if (id === folderId && !pageToken) return
    startLoading(); setFolderId(id); setPageToken(undefined)
    requestId.current = crypto.randomUUID()
  }
  const openPage = (token: string | undefined) => { startLoading(); setPageToken(token) }
  const start = async () => {
    const selected = listing?.path.at(-1)
    if (!selected || locked || loading) return
    const controller = new AbortController()
    startController.current = controller
    setStarting(true); setJobError('')
    try {
      const accepted = await startDriveImport(selected.id, includeSubfolders, requestId.current, controller.signal)
      if (controller.signal.aborted) return
      saveJobId(accepted.id); setJob(accepted); setJobId(accepted.id)
    } catch (cause) {
      if (!controller.signal.aborted) setJobError(cause instanceof Error ? cause.message : '取り込みを開始できませんでした。')
    } finally { if (!controller.signal.aborted) setStarting(false) }
  }
  return <section className="registration-section drive-picker" aria-label="Google Driveから一括取り込み">
    <h2>研究室のGoogle Drive</h2>
    <p>対象フォルダを開き、配下のPDF・PPTXをまとめて取り込みます。サーバーの自動取り込み結果もここに表示します。</p>
    <nav aria-label="Driveのフォルダ階層">{listing?.path.map((folder) =>
      <button type="button" key={folder.id} disabled={locked || loading} onClick={() => openFolder(folder.id)}>{folder.name} /</button>
    )}</nav>
    {loading ? <p role="status">Driveを読み込み中…</p> : error ? <div role="alert"><p>{error}</p><button type="button" disabled={locked} onClick={() => { startLoading(); setRetry((value) => value + 1) }}>再読み込み</button></div> : <>
      <ul>{listing?.items.map((item) => <li key={item.id}>
        {item.mimeType === 'application/vnd.google-apps.folder'
          ? <button type="button" disabled={locked} onClick={() => openFolder(item.id)}>📁 {item.name}</button>
          : <span>{item.name}</span>}
      </li>)}</ul>
      {listing?.items.length === 0 && <p>このページにPDF・PPTXまたはフォルダはありません。</p>}
      <div className="registration-actions">
        {pageToken && <button type="button" disabled={locked} onClick={() => openPage(undefined)}>最初のページ</button>}
        {listing?.nextPageToken && <button type="button" disabled={locked} onClick={() => openPage(listing.nextPageToken!)}>次のページ</button>}
      </div>
      <p>対象: {listing?.path.map((folder) => folder.name).join(' / ')}</p>
      <label><input type="checkbox" checked={includeSubfolders} disabled={locked} onChange={(event) => {
        setIncludeSubfolders(event.target.checked); requestId.current = crypto.randomUUID()
      }} /> 子フォルダも含める</label>
      <p>画面に表示されていないページの資料も対象です。登録済みの資料はスキップします。タイトルにはファイル名を使い、元のフォルダ階層を保存します。</p>
      <button type="button" className="registration-primary" disabled={locked || Boolean(jobId)} onClick={start}>{starting ? '開始しています…' : 'このフォルダを一括取り込み'}</button>
    </>}
    {jobError && <div role="alert"><p>{jobError}</p>{jobId && <button type="button" onClick={() => setPollRetry((value) => value + 1)}>進捗を再確認</button>}</div>}
    {job && <div className="registration-progress" role="status" aria-live="polite">
      <div>
        <strong>{job.status === 'failed' ? '一括取り込みに失敗しました' : job.status === 'completed' ? '一括取り込みが完了しました' : job.phase === 'scanning' ? '対象ファイルを確認中' : '資料を取り込み中'}</strong>
        <p>対象 {job.total}件 / 成功 {job.completed}件 / スキップ {job.skipped}件 / 失敗 {job.failed}件</p>
        {job.phase !== 'scanning' && job.total > 0 && <progress max={job.total} value={job.completed + job.skipped + job.failed} />}
        {job.error && <p>{job.error}</p>}
        {job.failed > 0 && <ul>{job.items.filter((item) => item.status === 'failed').map((item) => <li key={item.fileId}>{item.name}: {item.error}</li>)}</ul>}
        {active && <p>この画面を閉じても、サーバー側で取り込みを続けます。</p>}
        {!active && <button type="button" onClick={() => {
          saveJobId(null); setJobId(null); setJob(null); setJobError('')
          requestId.current = crypto.randomUUID()
        }}>別の取り込みを開始（失敗分の再試行も可能）</button>}
      </div>
    </div>}
  </section>
}
