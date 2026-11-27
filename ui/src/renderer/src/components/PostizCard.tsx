import { useCallback, useEffect, useRef, useState } from 'react'
import {
  api,
  getPublishingBackend,
  setPublishingBackend,
  type PublishingBackend
} from '../lib/api'
import { t } from '../lib/i18n'
import {
  type BackendStatus,
  type PostizConnection,
  type PostizHealth,
  type PostizStatus,
  POSTIZ_PLATFORMS,
  platformLabel
} from '../lib/uploadpost'

/** Settings for publishing through a self-hosted Postiz instance.
 *
 *  Why this replaces a paid provider: Postiz is open source (AGPL-3.0) and
 *  runs on the creator's own machine (or anywhere they like), so accounts,
 *  posts and scheduling cost nothing and no third party sits between the
 *  creator and their channels. That is the whole point, so this card must
 *  never ask for a subscription, show a plan, or hide the backend behind a
 *  signup.
 *
 *  Shape of the screen, in the order a person meets it: is the backend
 *  running, is it connected, which channels does it hold, then the settings
 *  nobody needs on the first day (all inside <details>).
 *
 *  Two rules it must never break: it never displays the stored key, and it
 *  never claims a channel is connected when Postiz has not said so.
 */

const POLL_MS = 4000

export default function PostizCard(): JSX.Element {
  const [kind, setKind] = useState<PublishingBackend>(getPublishingBackend())
  // Two open-source backends, one panel. The label is used in the copy so the
  // instructions name the program the person actually chose.
  const label = kind === 'openpost' ? 'OpenPost' : 'Postiz'
  const [installing, setInstalling] = useState<{ done: number; total: number } | null>(null)
  const [status, setStatus] = useState<PostizStatus | null>(null)
  const [backend, setBackend] = useState<BackendStatus | null>(null)
  const [health, setHealth] = useState<PostizHealth | null>(null)
  const [connections, setConnections] = useState<PostizConnection[]>([])
  const [chosen, setChosen] = useState<Record<string, string>>({})
  const [connectUrl, setConnectUrl] = useState('')

  const [baseUrl, setBaseUrl] = useState('')
  const [apiKey, setApiKey] = useState('')
  const [showKey, setShowKey] = useState(false)
  const [port, setPort] = useState(kind === 'openpost' ? 8080 : 4007)
  const [busy, setBusy] = useState('')
  const [notice, setNotice] = useState('')
  const [error, setError] = useState('')
  const [logs, setLogs] = useState('')

  const mounted = useRef(true)

  const load = useCallback(async (): Promise<void> => {
    try {
      const s = await api.postizStatus()
      if (!mounted.current) return
      setStatus(s)
      setBaseUrl((now) => now || s.base_url)
      // The backend folder is asked about whether or not publishing is on: a
      // fresh install needs to know whether the program is already downloaded
      // before it can offer to download it.
      const backendRow = await api.publishingBackend().catch(() => null)
      if (!mounted.current) return
      if (backendRow) {
        setBackend(backendRow)
        setPort((now) => (backendRow.port && backendRow.port !== now ? backendRow.port : now))
      }
      if (s.enabled && s.has_key) {
        // The channel list is only asked for when it is on: otherwise the
        // engine answers "not enabled" and every visit logs an error.
        const c = await api.postizConnections().catch(() => null)
        if (!mounted.current) return
        if (c) {
          setConnections(c.connections)
          setChosen(c.chosen)
          setConnectUrl(c.connect_url)
        }
      }
    } catch {
      /* the engine is not up yet */
    }
  }, [])

  useEffect(() => {
    mounted.current = true
    void load()
    const timer = window.setInterval(() => {
      // Only while something is actually starting; a settled backend does not
      // need a poll, and a laptop should not pay for one.
      if (backend?.job?.state === 'running') void load()
    }, POLL_MS)
    return () => {
      mounted.current = false
      window.clearInterval(timer)
    }
  }, [load, backend?.job?.state])

  const say = (m: string): void => {
    setError('')
    setNotice(m)
  }
  const failed = (e: unknown): void => {
    setNotice('')
    setError(String(e).replace(/^Error:\s*/, ''))
  }

  const withBusy = async (name: string, work: () => Promise<void>): Promise<void> => {
    setBusy(name)
    try {
      await work()
    } catch (e) {
      failed(e)
    } finally {
      if (mounted.current) setBusy('')
    }
  }

  const saveKey = (): void =>
    void withBusy('key', async () => {
      const got = await api.putPostizKey(apiKey.trim(), baseUrl.trim())
      setStatus(got)
      setApiKey('')
      setShowKey(false)
      say(`${t('Connected.')} ${got.accounts} ${t('channels found.')}`)
      await load()
    })

  const test = (): void =>
    void withBusy('test', async () => {
      const got = await api.postizTest()
      setHealth(got)
      if (got.authorised) say(`${label} ${t('answered with')} ${got.accounts} ${t('channels.')}`)
      else failed(got.error || `${label} ${t('did not answer.')}`)
    })

  const chooseBackend = (next: PublishingBackend): void => {
    if (next === kind) return
    setPublishingBackend(next)
    setKind(next)
    setPort(next === 'openpost' ? 8080 : 4007)
    setBaseUrl('')
    setStatus(null)
    setHealth(null)
    setConnections([])
    setNotice('')
    setError('')
    // Reloaded on the next tick so the request goes to the new prefix.
    setTimeout(() => void load(), 0)
  }

  const installBackend = (): void =>
    void withBusy('install', async () => {
      setInstalling({ done: 0, total: 0 })
      await api.installPublishingBackend()
      // The download is a background job; poll it so the panel shows real
      // progress instead of a spinner with no end.
      for (let i = 0; i < 600; i += 1) {
        await new Promise((resolve) => setTimeout(resolve, 2000))
        const got = await api.installPublishingBackendStatus()
        if (got.state === 'failed') {
          setInstalling(null)
          throw new Error(got.error || t('The download did not finish.'))
        }
        setInstalling({ done: got.done, total: got.total })
        if (got.state === 'done') {
          setInstalling(null)
          say(`${label} ${got.version || ''} ${t('downloaded. Press start.')}`.trim())
          await load()
          return
        }
      }
      setInstalling(null)
      throw new Error(t('The download is taking longer than expected. Try again later.'))
    })

  const startBackend = (): void =>
    void withBusy('start', async () => {
      const got = await api.startPublishingBackend(port)
      setBackend(got)
      say(
        kind === 'openpost'
          ? t('Starting OpenPost. It answers in a few seconds.')
          : t(
              'Starting Postiz. The first run downloads a few images, so this can take a few minutes.'
            )
      )
    })

  const stopBackend = (): void =>
    void withBusy('stop', async () => {
      const got = await api.stopPublishingBackend()
      if (!got.ok) throw new Error(got.error || t('Could not stop the backend.'))
      say(t('Publishing backend stopped.'))
      await load()
    })

  const lockRegistration = (): void =>
    void withBusy('lock', async () => {
      await api.setPublishingRegistration(false)
      say(t('Sign-ups closed. Only your account can use this instance now.'))
      await load()
    })

  const backup = (): void =>
    void withBusy('backup', async () => {
      const got = await api.backupPublishingBackend()
      if (!got.ok) throw new Error(t('There is nothing to back up yet.'))
      say(
        got.database_dumped
          ? `${t('Backed up to')} ${got.folder}`
          : `${t('Configuration backed up to')} ${got.folder}. ${t('The database was not running.')}`
      )
    })

  const showLogs = (): void =>
    void withBusy('logs', async () => {
      const got = await api.publishingLogs(200)
      setLogs(got.ok ? got.logs : got.error)
    })

  const open = (url: string): void => {
    // A self-hosted instance is at an address the creator chose, so it goes
    // through the publishing-specific channel rather than the host allow-list.
    void (window.studio.openPublishing ?? window.studio.openExternal)(url)
    // Coming back from the browser is the moment a channel has just been
    // added, so refresh then rather than asking the person to reload.
    window.addEventListener('focus', () => void load(), { once: true })
  }

  const pickAccount = (platform: string, id: string): void =>
    void withBusy(`pick-${platform}`, async () => {
      const got = await api.choosePostizAccounts({ [platform]: id })
      setChosen(got.chosen)
      say(t('Channel saved.'))
    })

  const toggle = (enabled: boolean): void =>
    void withBusy('toggle', async () => {
      const got = await api.patchPostizSettings({ enabled })
      setStatus(got)
      if (enabled) await load()
    })

  const ready = Boolean(status?.has_key)
  const live = connections.filter((c) => c.platform && !c.disabled)
  const unsupported = connections.filter((c) => !c.platform)
  const channels = POSTIZ_PLATFORMS.map((id) => {
    const mine = live.filter((c) => c.platform === id)
    return { id, mine, chosenId: chosen[id] || mine[0]?.id || '' }
  })

  return (
    <section className="card space-y-4" aria-label={t('Self-hosted publishing')}>
      <div className="flex items-start justify-between gap-4">
        <div className="min-w-0">
          <h3 className="font-semibold">{t('Publishing')}</h3>
          <div className="mt-2 inline-flex rounded-md border border-raised overflow-hidden text-xs">
            {(['openpost', 'postiz'] as const).map((option) => (
              <button
                key={option}
                className={`px-2 py-1 ${
                  kind === option ? 'bg-accent text-white' : 'text-muted hover:text-ink'
                }`}
                onClick={() => chooseBackend(option)}
                aria-pressed={kind === option}
              >
                {option === 'openpost' ? t('OpenPost (no Docker)') : t('Postiz (Docker)')}
              </button>
            ))}
          </div>
          <p className="text-xs text-muted mt-1 max-w-xl">
            {kind === 'openpost'
              ? t(
                  'Clips are published through OpenPost, a free open-source scheduler that runs on this PC as a single program. Your accounts stay yours: no subscription, no credits, no limit on posts, and no Docker.'
                )
              : t(
                  'Clips are published through Postiz, a free open-source scheduler you run yourself. Your accounts stay yours: no subscription, no credits, no limit on posts.'
                )}
          </p>
        </div>
        <label className="inline-flex items-center gap-2 text-sm shrink-0">
          <input
            type="checkbox"
            checked={Boolean(status?.enabled)}
            disabled={busy === 'toggle' || !ready}
            onChange={(e) => toggle(e.target.checked)}
            aria-label={t('Enable self-hosted publishing')}
          />
          {status?.enabled ? t('On') : t('Off')}
        </label>
      </div>

      {/* One line that says whether it works, before anything else. */}
      {ready && (
        <div className="flex items-center gap-2 text-xs flex-wrap">
          <span
            className={
              status?.last_seen_at
                ? 'text-success'
                : 'text-warn'
            }
          >
            ●
          </span>
          <span className="text-ink font-medium">{status?.last_seen_name || status?.instance}</span>
          <span className="text-muted">
            {connections.length
              ? `${connections.length} ${t('channels')}`
              : t('no channels connected yet')}
          </span>
          <button
            className="btn-ghost !py-0.5 !px-2 text-[11px]"
            disabled={busy === 'test'}
            onClick={test}
          >
            {busy === 'test' ? t('Checking…') : t('Test connection')}
          </button>
          <button className="btn-ghost !py-0.5 !px-2 text-[11px]" onClick={() => open(connectUrl || status?.base_url || '')}>
            {`${t('Open')} ${label} ↗`}
          </button>
        </div>
      )}

      {/* ---- step 1: the backend -------------------------------------- */}
      {!status?.enabled && (
        <div className="space-y-3">
          <div className="border border-raised rounded-lg p-3 space-y-2">
            <p className="text-sm font-medium">
              {kind === 'openpost'
                ? t('OpenPost runs as one program on this PC. No Docker.')
                : t('Where should Postiz run?')}
            </p>
            <p className="text-xs text-muted">
              {kind === 'openpost'
                ? t(
                    'OpenPost is a single Windows program with its own database. Clips Kitty downloads it once (about 490 MB), starts it on the port below, and stops it when you ask. Nothing else is installed, no administrator prompt appears, and no WSL or Docker Desktop is needed. You can also point at an instance you already run.'
                  )
                : t(
                    'Clips Kitty can run it for you in Docker on this PC, or you can point at an instance you already have on a server or NAS.'
                  )}
            </p>
            {kind === 'openpost' && backend && !backend.installed && (
              <div className="flex items-center gap-2 flex-wrap">
                <button
                  className="btn-accent !py-1 !px-3 text-xs"
                  disabled={Boolean(busy)}
                  onClick={installBackend}
                >
                  {busy === 'install' ? t('Downloading…') : t('Download OpenPost (490 MB)')}
                </button>
                {installing && (
                  <span className="text-xs text-muted">
                    {installing.total
                      ? `${Math.round((installing.done / installing.total) * 100)}%`
                      : `${Math.round(installing.done / (1024 * 1024))} MB`}
                  </span>
                )}
              </div>
            )}

            <div className="flex flex-wrap items-end gap-2">
              <div className="flex items-center gap-2">
                <span className="label !mb-0">{t('Port')}</span>
                <input
                  className="input !py-1 text-sm w-20"
                  type="number"
                  min={1024}
                  max={65535}
                  value={port}
                  onChange={(e) => setPort(Number(e.target.value) || 4007)}
                  aria-label={`${t('Port for the local')} ${label}`}
                />
              </div>
              <button
                className="btn-accent !py-1 !px-3 text-xs"
                disabled={Boolean(busy)}
                onClick={startBackend}
              >
                {busy === 'start'
                  ? t('Starting…')
                  : backend?.running
                    ? t('Start again')
                    : kind === 'openpost'
                      ? t('Start OpenPost for me')
                      : t('Start Postiz for me')}
              </button>
              {backend?.running && (
                <button
                  className="btn-ghost !py-1 !px-3 text-xs"
                  disabled={Boolean(busy)}
                  onClick={stopBackend}
                >
                  {t('Stop')}
                </button>
              )}
            </div>

            {/* What is actually wrong, in the words of the fix. */}
            {kind === 'postiz' && backend && !backend.docker && (
              <p className="text-xs text-warn">{backend.install_hint}</p>
            )}
            {backend && backend.docker && !backend.engine_running && (
              <p className="text-xs text-warn">{backend.install_hint}</p>
            )}
            {backend?.job?.state === 'failed' && (
              <p className="text-xs text-error">{backend.job.error}</p>
            )}
            {backend?.job?.state === 'done' && backend.job.result?.ready === false && (
              <p className="text-xs text-warn">
                {`${label} ${t('is starting but has not answered yet. Give it a moment, then test the connection.')}`}
              </p>
            )}
            {backend?.running && (
              <p className="text-xs text-success">
                {t('Running at')} {backend.url}.
              </p>
            )}

            <div className="border-t border-raised pt-2 space-y-2">
              <p className="text-xs text-muted">{t('Or use an instance you already run:')}</p>
              <div className="flex gap-2 flex-wrap">
                <input
                  className="input flex-1 !py-1 text-sm min-w-52"
                  value={baseUrl}
                  placeholder={kind === 'openpost' ? 'http://localhost:8080' : 'http://localhost:4007'}
                  onChange={(e) => setBaseUrl(e.target.value)}
                  aria-label={`${label} ${t('address')}`}
                  spellCheck={false}
                />
              </div>
            </div>
          </div>
        </div>
      )}

      {/* ---- step 2: the key ------------------------------------------ */}
      {!ready && (
        <ol className="space-y-2 text-xs">
          <li className="flex gap-2">
            <span className="text-muted shrink-0">1.</span>
            <span className="text-ink">
              {`${t('Start')} ${label} ${t('above, or paste the address of your own instance')}`}
            </span>
          </li>
          <li className="flex gap-2">
            <span className="text-muted shrink-0">2.</span>
            <div>
              <span className="text-ink">
                {t('Open it in your browser and create the account it asks for. That is your own admin account; it never leaves your machine.')}
              </span>
              <button
                className="btn-ghost !py-0.5 !px-2 text-[11px] ml-2"
                onClick={() => open(baseUrl || 'http://localhost:4007')}
              >
                {t('Open ↗')}
              </button>
            </div>
          </li>
          <li className="flex gap-2">
            <span className="text-muted shrink-0">3.</span>
            <span className="text-ink">
              {kind === 'openpost'
                ? t(
                    'In OpenPost go to Settings → Personal → Developer, create a token with the write scope for this workspace, and copy it.'
                  )
                : t('In Postiz go to Settings → Developers, create a public API key, and copy it.')}
            </span>
          </li>
          <li className="flex gap-2">
            <span className="text-muted shrink-0">4.</span>
            <span className="text-ink">{t('Paste it here and press Connect.')}</span>
          </li>
        </ol>
      )}

      <div className="space-y-2">
        <label className="label block" htmlFor="postiz-key">
          {`${label} ${t('API key')}`}
        </label>
        {status?.has_key ? (
          <div className="flex items-center gap-2 flex-wrap text-sm">
            <span className="text-success">
              ● {t('Connected')}
              {status.key_tail && <span className="text-muted"> ····{status.key_tail}</span>}
            </span>
            <button
              className="btn-ghost !py-0.5 !px-2 text-[11px]"
              disabled={Boolean(busy)}
              onClick={() =>
                void withBusy('remove', async () => {
                  const got = await api.deletePostizKey()
                  setStatus(got)
                  setConnections([])
                  setChosen({})
                  say(t('Key removed.'))
                })
              }
            >
              {t('Remove')}
            </button>
            {status.storage && (
              <span className="text-[11px] text-muted">
                {t('Stored with')} {status.storage}
              </span>
            )}
          </div>
        ) : (
          <div className="flex gap-2 flex-wrap">
            <input
              id="postiz-key"
              className="input flex-1 !py-1 text-sm min-w-52"
              type={showKey ? 'text' : 'password'}
              value={apiKey}
              placeholder={`${t('Paste the API key from')} ${label}`}
              onChange={(e) => setApiKey(e.target.value)}
              autoComplete="off"
              spellCheck={false}
            />
            <button className="btn-ghost !py-1 !px-3 text-xs" onClick={() => setShowKey((v) => !v)}>
              {showKey ? t('Hide') : t('Show')}
            </button>
            <button
              className="btn-accent !py-1 !px-3 text-xs"
              disabled={Boolean(busy) || !apiKey.trim()}
              onClick={saveKey}
            >
              {busy === 'key' ? t('Checking…') : t('Connect')}
            </button>
          </div>
        )}
      </div>

      {/* ---- accounts -------------------------------------------------- */}
      {ready && status?.enabled && (
        <div className="space-y-2">
          <div className="flex items-center justify-between gap-2">
            <p className="label !mb-0">{t('Connected channels')}</p>
            <button
              className="btn-ghost !py-0.5 !px-2 text-[11px]"
              onClick={() => open(connectUrl || status?.base_url || '')}
            >
              {t('Add a channel ↗')}
            </button>
          </div>

          {!connections.length ? (
            <p className="text-xs text-muted">
              {kind === 'openpost'
                ? t(
                    'No channels yet. Open OpenPost, connect the accounts you want to post to, then come back: Clips Kitty reads them from there.'
                  )
                : t(
                    'No channels yet. Add the accounts you want to post to in Postiz, then come back: Clips Kitty reads them from there.'
                  )}
            </p>
          ) : (
            <div className="border border-raised rounded-lg divide-y divide-raised">
              {channels.map(({ id, mine, chosenId }) => {
                const connected = Boolean(mine.length)
                return (
                  <div key={id} className="flex items-center gap-2 px-2 py-1.5 text-xs">
                    <span className={connected ? 'text-success' : 'text-muted'}>
                      {connected ? '●' : '○'}
                    </span>
                    <span className="w-24 shrink-0">{platformLabel(id)}</span>
                    {connected ? (
                      mine.length > 1 ? (
                        <select
                          className="input !py-0.5 text-xs flex-1"
                          value={chosenId}
                          aria-label={`${platformLabel(id)} ${t('channel')}`}
                          onChange={(e) => pickAccount(id, e.target.value)}
                        >
                          {mine.map((c) => (
                            <option key={c.id} value={c.id}>
                              {c.name || c.profile || c.id}
                            </option>
                          ))}
                        </select>
                      ) : (
                        <span className="text-muted flex-1 truncate">
                          {mine[0].name || mine[0].profile}
                        </span>
                      )
                    ) : (
                      <span className="text-muted flex-1">
                        {t('not connected')}
                        <button
                          className="text-accent ml-1.5 hover:underline"
                          onClick={() => open(connectUrl || status?.base_url || '')}
                        >
                          {t('connect')}
                        </button>
                      </span>
                    )}
                  </div>
                )
              })}
            </div>
          )}

          {unsupported.length > 0 && (
            <p className="text-[11px] text-muted">
              {t('In Postiz but not used for clips:')}{' '}
              {unsupported
                .map((c) => `${c.name} (${c.identifier})`)
                .slice(0, 6)
                .join(', ')}
              . {t('Clips Kitty only publishes vertical video.')}
            </p>
          )}
        </div>
      )}

      {/* ---- everything else, folded away ------------------------------ */}
      {ready && (
        <details className="text-xs">
          <summary className="cursor-pointer text-muted">{t('Publishing settings')}</summary>
          <div className="space-y-3 mt-2">
            <div>
              <label className="label block" htmlFor="postiz-standing">
                {t('Added to every caption')}
              </label>
              <textarea
                id="postiz-standing"
                className="input text-sm w-full"
                rows={2}
                value={status?.common_description || ''}
                placeholder={t('e.g. Follow for daily clips')}
                onChange={(e) =>
                  setStatus((s) => (s ? { ...s, common_description: e.target.value } : s))
                }
                onBlur={(e) =>
                  void withBusy('standing', async () => {
                    const got = await api.patchPostizSettings({
                      common_description: e.target.value
                    })
                    setStatus(got)
                    say(t('Saved.'))
                  })
                }
              />
            </div>

            <div>
              <label className="label block" htmlFor="postiz-upload-max">
                {t('Largest clip to send (MB)')}
              </label>
              <input
                id="postiz-upload-max"
                className="input !py-1 text-sm w-28"
                type="number"
                min={16}
                max={4096}
                value={status?.max_upload_mb || 512}
                onChange={(e) =>
                  setStatus((s) => (s ? { ...s, max_upload_mb: Number(e.target.value) } : s))
                }
                onBlur={(e) =>
                  void withBusy('maxmb', async () => {
                    const got = await api.patchPostizSettings({
                      max_upload_mb: Number(e.target.value) || 512
                    })
                    setStatus(got)
                    say(t('Saved.'))
                  })
                }
              />
              <p className="text-[11px] text-muted">
                {t('Bigger clips are re-encoded for the upload. The original is kept.')}
              </p>
            </div>

            <div className="space-y-1.5">
              <p className="label !mb-0">{t('Backend')}</p>
              <div className="flex flex-wrap items-center gap-2">
                <button
                  className="btn-ghost !py-0.5 !px-2 text-[11px]"
                  disabled={Boolean(busy)}
                  onClick={backup}
                >
                  {t('Back up')}
                </button>
                {backend?.docker && (
                  <>
                    <button
                      className="btn-ghost !py-0.5 !px-2 text-[11px]"
                      disabled={Boolean(busy)}
                      onClick={startBackend}
                    >
                      {t('Start')}
                    </button>
                    <button
                      className="btn-ghost !py-0.5 !px-2 text-[11px]"
                      disabled={Boolean(busy)}
                      onClick={stopBackend}
                    >
                      {t('Stop')}
                    </button>
                  </>
                )}
                {backend?.registration === 'true' && (
                  <button
                    className="btn-ghost !py-0.5 !px-2 text-[11px]"
                    disabled={Boolean(busy)}
                    onClick={lockRegistration}
                  >
                    {t('Close sign-ups')}
                  </button>
                )}
                <button
                  className="btn-ghost !py-0.5 !px-2 text-[11px]"
                  disabled={Boolean(busy)}
                  onClick={showLogs}
                >
                  {t('Troubleshooting log')}
                </button>
              </div>
              <p className="text-[11px] text-muted">
                {t(
                  'Backing up copies the address, the secrets and a database dump into the publishing folder. Without the secrets the connected accounts cannot be restored.'
                )}
              </p>
              {logs && (
                <pre className="text-[10px] bg-raised/40 rounded p-2 max-h-48 overflow-auto whitespace-pre-wrap">
                  {logs}
                </pre>
              )}
            </div>

            <p className="text-[11px] text-muted">
              {t(
                'Scheduling, daily limits and automatic publishing live in the publish dialog and under Automation, not here — nothing is duplicated on this screen.'
              )}
            </p>
          </div>
        </details>
      )}

      {health && !health.authorised && health.error && (
        <p className="text-xs text-warn">{health.error}</p>
      )}
      {notice && <p className="text-xs text-success">{notice}</p>}
      {error && <p className="text-xs text-error">{error}</p>}
    </section>
  )
}
