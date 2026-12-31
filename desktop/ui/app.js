'use strict'

const get = id => document.getElementById(id)
const invoke = command => window.__TAURI__.core.invoke(command)
const steps = [...document.querySelectorAll('li')]
let previousLog = ''
let lastPercent = 0
let previousPhase = ''
let previousStep = ''
let stepStarted = 0
let lastBytes = 0
let lastSample = 0

function speed(rate) {
  if (rate >= 1_000_000) return (rate / 1_000_000).toFixed(1) + ' MB/s'
  if (rate >= 1_000) return (rate / 1_000).toFixed(1) + ' KB/s'
  return Math.round(rate) + ' B/s'
}

function transferLine(message, transfer) {
  const { source, index, count, retry, reason, received, total, bytes_per_second, elapsed } = transfer || {}
  const now = performance.now()
  const key = [message, source, index, transfer?.file].join('|')
  if (key !== previousStep) {
    previousStep = key
    stepStarted = lastSample = now
    lastBytes = 0
  }
  const seconds = Math.max(elapsed || 0, Math.floor((now - stepStarted) / 1000))
  const origin = source && source + (index ? ' ' + index + (count ? '/' + count : '') : '')
  const change = retry && (reason ? reason + '，换源重试' : '换源重试')
  const parts = []
  if (received != null) {
    if (received !== lastBytes) {
      lastBytes = received
      lastSample = now
    }
    const mb = bytes => (bytes / 1_000_000).toFixed(1)
    parts.push(mb(received) + (total > 0 ? ' / ' + mb(total) : '') + ' MB')
    parts.push(speed(now - lastSample > 2000 ? 0 : bytes_per_second || 0))
    parts.push(origin, change)
  } else {
    parts.push(origin, change, '已用时 ' + seconds + 's')
  }
  return parts.filter(Boolean).join(' · ')
}

function render({ percent, message, first_run, phase, failed, log = [], transfer }) {
  if (previousPhase === 'failed' || (previousPhase === 'ready' && phase !== 'ready')) {
    lastPercent = 0
    previousStep = ''
  }
  previousPhase = failed ? 'failed' : phase
  const value = Math.max(lastPercent, Math.min(100, percent || 0))
  lastPercent = value
  const closing = phase === 'closing'
  const updating = phase === 'updating'
  const importing = phase === 'importing'
  document.body.classList.toggle('failed', failed)
  get('phase').textContent = failed ? '需要处理' : closing ? '收尾中' : importing ? '本地迁移' : updating ? '轻量更新' : first_run ? '首次启动' : '准备中'
  get('title').textContent = failed ? '启动遇到问题' : closing ? '正在安全退出' : importing ? '正在导入已有数据' : updating ? '正在更新应用' : first_run ? `欢迎使用${document.title}` : '欢迎回来'
  get('hint').textContent = failed
    ? '请按下方提示处理后重试。如果修改了目录设置，请退出并重新打开应用。'
    : closing ? '正在保存状态并关闭浏览器和本地服务。'
    : importing ? '原目录和当前桌面数据都会保留。副本通过自检后会自动打开工作台。'
    : updating ? '账号和排班会保留。更新完成后，服务将自动启动。'
    : first_run ? '首次启动会下载运行环境。以后打开时，会优先使用本机缓存。'
    : '正在检查本地环境和服务状态，稍后将自动进入工作台。'
  get('message').textContent = message || '正在检查本地环境'
  get('percent').textContent = value + '%'
  get('bar').value = value
  get('transfer').textContent = transferLine(message, transfer)
  get('transfer').hidden = get('percent').hidden = get('bar').hidden = failed || closing
  document.querySelector('ol').hidden = failed || closing || updating || importing
  document.querySelector('.actions').hidden = !failed
  const active = steps.filter(step => Number(step.dataset.progress) <= value).length - 1
  steps.forEach((step, i) => {
    step.className = i < active || value === 100 ? 'done' : i === active ? 'active' : ''
  })
  const recent = log.join('\n')
  if (recent !== previousLog) {
    previousLog = recent
    get('recent').textContent = recent
    get('recent').scrollTop = get('recent').scrollHeight
  }
}

async function refresh() {
  try {
    render(await invoke('startup_status'))
  } catch {
    render({ percent: 0, message: '暂时无法连接桌面服务。', failed: true, log: ['请重新打开应用。'] })
  }
  setTimeout(refresh, 300)
}

async function action(id, command) {
  get(id).disabled = true
  get('feedback').textContent = ''
  try {
    await invoke(command)
  } catch {
    get('feedback').textContent = '暂时无法完成操作，请重新打开应用。'
  } finally {
    get(id).disabled = false
  }
}

get('retry').onclick = () => action('retry', 'retry_startup')
get('log').onclick = () => action('log', 'show_log')
refresh()
