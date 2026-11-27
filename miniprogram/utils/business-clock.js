const CHINA_STANDARD_TIME_OFFSET_MS = 8 * 60 * 60 * 1000

function chinaBusinessDateTime(value) {
  if (!value) return ''
  const timestamp = Date.parse(value)
  if (!Number.isFinite(timestamp)) return ''
  return new Date(timestamp + CHINA_STANDARD_TIME_OFFSET_MS).toISOString().slice(0, 19).replace('T', ' ')
}

module.exports = { chinaBusinessDateTime }
