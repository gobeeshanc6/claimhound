import { describe, expect, it } from 'vitest'
import { date, humanise, money } from './format'

describe('format', () => {
  it('shows money in dollars with cents', () => {
    expect(money('3738.04')).toBe('$3,738.04')
    expect(money(0)).toBe('$0.00')
  })

  it('shows dates the British way', () => {
    expect(date('2026-08-21')).toBe('21 Aug 2026')
  })

  it('turns codes into words', () => {
    expect(humanise('awaiting_sign_off')).toBe('Awaiting sign off')
    expect(humanise('pre_existing')).toBe('Pre existing')
  })
})
