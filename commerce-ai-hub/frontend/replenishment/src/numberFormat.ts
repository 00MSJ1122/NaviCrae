// Formatting is display-only. Procurement calculations keep their original decimal values.
export function numberText(value: unknown, digits = 2): string {
  if (value === null || value === undefined || value === '') return '—'
  const n = Number(value)
  if (!Number.isFinite(n)) return '—'
  if (n !== 0 && Math.abs(n) < 0.0001) return n.toExponential(2)
  return new Intl.NumberFormat('zh-CN', {maximumFractionDigits: digits}).format(n)
}
export function compactNumber(value: unknown, digits = 2): string {
  const n = Number(value)
  if (value !== null && value !== '' && Number.isFinite(n) && Math.abs(n) >= 100000000)
    return numberText(n / 100000000, digits) + '亿'
  return numberText(value, digits)
}
export function amountText(value: unknown): string {
  if (value === null || value === undefined || value === '') return '—'
  const n = Number(value)
  return Number.isFinite(n) ? new Intl.NumberFormat('zh-CN', {minimumFractionDigits:2, maximumFractionDigits:2}).format(n) : '—'
}
