import type { ReactNode } from 'react'

import { cx } from '../lib/cx'

export type BadgeTone = 'positive' | 'negative' | 'warning' | 'info' | 'neutral' | 'muted'
export type BadgeSize = 'sm' | 'md'

export const BADGE_TONES: Record<BadgeTone, { surface: string; dot: string }> = {
  positive: {
    surface: 'border-emerald-400/50 bg-emerald-400/10 text-emerald-300',
    dot: 'bg-emerald-400',
  },
  negative: {
    surface: 'border-risk/55 bg-risk/10 text-risk',
    dot: 'bg-risk',
  },
  warning: {
    surface: 'border-amber-400/50 bg-amber-400/10 text-amber-300',
    dot: 'bg-amber-400',
  },
  info: {
    surface: 'border-sky-400/50 bg-sky-400/10 text-sky-300',
    dot: 'bg-sky-400',
  },
  neutral: {
    surface: 'border-line bg-raised/70 text-muted',
    dot: 'bg-muted',
  },
  muted: {
    surface: 'border-line-soft bg-bg/40 text-muted',
    dot: 'bg-faint',
  },
}

const BADGE_SIZES: Record<BadgeSize, string> = {
  sm: 'h-5 px-2 gap-1.5 text-[10px] tracking-[0.12em]',
  md: 'h-8 px-3.5 gap-2 text-[11px] tracking-[0.16em] font-medium',
}

type BadgeProps = {
  tone?: BadgeTone
  size?: BadgeSize
  dot?: boolean
  pulse?: boolean
  title?: string
  className?: string
  children: ReactNode
}

/** Unified non-interactive status pill. Avoids unlayered `.caps` so tracking stays predictable. */
export function Badge({
  tone = 'neutral',
  size = 'sm',
  dot = false,
  pulse = false,
  title,
  className,
  children,
}: BadgeProps) {
  const palette = BADGE_TONES[tone]
  return (
    <span
      title={title}
      className={cx(
        'tnum inline-flex shrink-0 items-center justify-center rounded-full border font-mono uppercase leading-none whitespace-nowrap',
        BADGE_SIZES[size],
        palette.surface,
        className,
      )}
    >
      {dot ? (
        <span
          aria-hidden="true"
          className={cx(
            'shrink-0 rounded-full',
            size === 'md' ? 'size-2' : 'size-1.5',
            palette.dot,
            pulse && 'animate-pulse-line',
          )}
        />
      ) : null}
      {children}
    </span>
  )
}
