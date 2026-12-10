// WhatsApp клиента -> ИИ-администратор (ядро core/api.py на 127.0.0.1:8765).
// Запуск:  node index.mjs <biz_id> <номер_клиента_7XXXXXXXXXX>
// Первый запуск печатает 8-значный КОД ПРИВЯЗКИ (и пишет в pair_<biz_id>.txt):
//   клиент: WhatsApp -> Связанные устройства -> Привязка устройства -> «Привязать по номеру телефона» -> вводит код.
// Правила: группы/статусы игнорируем; если владелец сам ответил в чате с телефона — бот молчит в этом чате 3 часа;
// записи/передачи админу -> уведомление владельцу в «Сообщения себе».
import makeWASocket, { useMultiFileAuthState, DisconnectReason, fetchLatestBaileysVersion } from '@whiskeysockets/baileys'
import pino from 'pino'
import fs from 'fs'
import path from 'path'
import { fileURLToPath } from 'url'

const DIR = path.dirname(fileURLToPath(import.meta.url))
const [BIZ, PHONE] = process.argv.slice(2)
if (!BIZ || !/^\w+$/.test(BIZ)) { console.error('usage: node index.mjs <biz_id> <phone>'); process.exit(1) }
const API = 'http://127.0.0.1:8765'
import { readFileSync } from 'fs'
const KEY = (() => { try { return readFileSync(new URL('../../data/api_secret.txt', import.meta.url), 'utf8').trim() } catch { return '' } })()
const PAUSE_MS = 3 * 3600 * 1000
const paused = new Map()      // jid -> until ts (владелец отвечает сам)
const botSent = new Set()     // id сообщений, отправленных ботом
const log = (...a) => console.log(new Date().toISOString().slice(0, 19), BIZ, ...a)

async function api(p, body) {
  const r = await fetch(API + p, body ? { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Api-Key': KEY }, body: JSON.stringify(body) } : { headers: { 'X-Api-Key': KEY } })
  return r.json()
}

function textOf(m) {
  const x = m.message || {}
  return x.conversation || x.extendedTextMessage?.text || x.imageMessage?.caption || x.videoMessage?.caption || ''
}

async function start() {
  const { state, saveCreds } = await useMultiFileAuthState(path.join(DIR, 'auth_' + BIZ))
  const { version } = await fetchLatestBaileysVersion()
  const sock = makeWASocket({ version, auth: state, logger: pino({ level: 'silent' }), browser: ['Admin 24/7', 'Chrome', '1.0'], markOnlineOnConnect: false })
  sock.ev.on('creds.update', saveCreds)

  if (!sock.authState.creds.registered) {
    if (!PHONE) { console.error('нужен номер клиента для кода привязки'); process.exit(1) }
    setTimeout(async () => {
      const code = await sock.requestPairingCode(PHONE.replace(/\D/g, ''))
      fs.writeFileSync(path.join(DIR, `pair_${BIZ}.txt`), code)
      log('КОД ПРИВЯЗКИ:', code)
    }, 3000)
  }

  sock.ev.on('connection.update', ({ connection, lastDisconnect }) => {
    if (connection === 'open') log('подключено как', sock.user?.id)
    if (connection === 'close') {
      const code = lastDisconnect?.error?.output?.statusCode
      log('отключено', code)
      if (code === DisconnectReason.loggedOut) { log('владелец отвязал устройство — стоп'); process.exit(0) }
      setTimeout(start, 5000)
    }
  })

  const self = () => (sock.user?.id || '').replace(/:\d+@/, '@')
  const notifyOwner = (t) => sock.sendMessage(self(), { text: '🤖 Админ 24/7: ' + t }).catch(() => {})

  sock.ev.on('messages.upsert', async ({ messages, type }) => {
    if (type !== 'notify') return
    for (const m of messages) {
      const jid = m.key.remoteJid || ''
      if (!jid.endsWith('@s.whatsapp.net') || jid === self()) continue   // без групп, статусов, «себе»
      if (m.key.fromMe) {                                              // владелец ответил сам
        if (!botSent.has(m.key.id)) { paused.set(jid, Date.now() + PAUSE_MS); log('пауза (ответил владелец)', jid) }
        continue
      }
      const text = textOf(m).trim()
      if (!text) continue
      if ((paused.get(jid) || 0) > Date.now()) continue
      try {
        await sock.readMessages([m.key])
        await sock.sendPresenceUpdate('composing', jid)
        const r = await api('/handle', { biz_id: BIZ, chat_key: 'wa' + jid.split('@')[0], text })
        if (!r.reply) { log('нет ответа', r.error); continue }
        const sent = await sock.sendMessage(jid, { text: r.reply })
        botSent.add(sent.key.id)
        for (const e of r.events || []) {
          if (e.type === 'booking') notifyOwner('✅ Новая запись: ' + e.text)
          if (e.type === 'cancel') notifyOwner('❌ Отмена: ' + e.text)
          if (e.type === 'handoff') notifyOwner(`🙋 Нужен человек: +${jid.split('@')[0]} — «${e.text}»`)
        }
      } catch (e) { log('ошибка', e.message) }
    }
  })

  setInterval(async () => {              // напоминания клиентам за 24 ч и 2 ч
    try {
      for (const r of await api('/reminders?biz_id=' + BIZ)) {
        if (!String(r.chat).startsWith('wa')) continue
        const sent = await sock.sendMessage(r.chat.slice(2) + '@s.whatsapp.net', { text: r.text })
        botSent.add(sent.key.id)
      }
    } catch (e) { }
  }, 60000)
}

start()
