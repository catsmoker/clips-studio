// Embed the app icon into Clips Studio.exe after packaging.
//
// electron-builder normally does this itself, with a tool called rcedit that
// ships inside its winCodeSign download. That download also contains macOS
// symlinks, and extracting those needs Developer Mode or admin rights — on an
// ordinary Windows account the whole step fails with "Cannot create symbolic
// link", which is why signAndEditExecutable is off in electron-builder.yml.
//
// The side effect was that the packaged .exe kept Electron's default atom
// icon: verified by extracting the icon straight out of a built exe. The
// desktop shortcut, taskbar and Alt-Tab all showed it, which is the first
// thing a creator sees.
//
// rcedit itself extracts from that archive perfectly well — only the symlinks
// fail. So we call it ourselves here, after the app directory is built and
// before the zip and installer payload are compressed from it.

const { execFileSync } = require('node:child_process')
const { existsSync, mkdirSync, readdirSync, writeFileSync } = require('node:fs')
const { join } = require('node:path')

/** rcedit lives in a hash-named folder under the electron-builder cache. */
function findRcedit() {
  const cache = join(
    process.env.LOCALAPPDATA || '',
    'electron-builder',
    'Cache',
    'winCodeSign'
  )
  if (!existsSync(cache)) return null
  for (const entry of readdirSync(cache)) {
    const candidate = join(cache, entry, 'rcedit-x64.exe')
    if (existsSync(candidate)) return candidate
  }
  return null
}

/** Fetch rcedit ourselves when electron-builder's cache does not have it.
 *
 * After a fresh install there is no winCodeSign cache at all, so every build
 * fell back to Electron's atom icon on the exe, the shortcut and the taskbar —
 * the fork looked like a different application. rcedit is a 2 MB tool of its
 * own (MIT, electron/rcedit); downloading it into build/.cache keeps the build
 * free of the macOS symlinks that broke electron-builder's own download, and
 * the file is gitignored so it never enters the repository.
 */
async function fetchRcedit() {
  const dir = join(__dirname, '.cache')
  const target = join(dir, 'rcedit-x64.exe')
  if (existsSync(target)) return target
  mkdirSync(dir, { recursive: true })
  const url = 'https://github.com/electron/rcedit/releases/download/v2.0.0/rcedit-x64.exe'
  console.log(`  • afterPack: downloading rcedit from ${url}`)
  const res = await fetch(url, { redirect: 'follow' })
  if (!res.ok) throw new Error(`rcedit download failed: HTTP ${res.status}`)
  const bytes = Buffer.from(await res.arrayBuffer())
  if (bytes.length < 500_000) throw new Error('rcedit download was too small')
  writeFileSync(target, bytes)
  return target
}

exports.default = async function afterPack(context) {
  if (context.electronPlatformName !== 'win32') return

  const exe = join(context.appOutDir, `${context.packager.appInfo.productFilename}.exe`)
  const icon = join(__dirname, 'icon.ico')

  if (!existsSync(icon)) {
    console.warn('  • afterPack: no build/icon.ico — app will keep the default icon')
    return
  }
  const rcedit = findRcedit() || (await fetchRcedit().catch((e) => {
    console.warn(`  • afterPack: could not get rcedit (${e.message})`)
    return null
  }))
  if (!rcedit) {
    // Not fatal: the installer still builds, it just looks generic. Better a
    // warning than a failed release build.
    console.warn('  • afterPack: no rcedit available;')
    console.warn('    the app exe keeps the default Electron icon.')
    return
  }

  execFileSync(rcedit, [exe, '--set-icon', icon], { stdio: 'inherit' })
  console.log(`  • afterPack: embedded ${icon} into ${exe}`)
}
