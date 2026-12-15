'use client'

import { KeyboardEvent, useRef } from 'react'
import moment from '@/lib/moment'

const ISO = 'YYYY-MM-DD'
// Days a reservation can be collected on, today included
export const RESERVE_DAYS = 15

// Today in Moscow, as YYYY-MM-DD: Django checks the date against its own today (TIME_ZONE is Europe/Moscow), so the
// calendar never offers a day that it would call past, whatever the device's time zone
export function moscowToday() {
  return new Intl.DateTimeFormat('en-CA', { timeZone: 'Europe/Moscow' }).format(new Date())
}

const capitalize = (text: string) => text.charAt(0).toUpperCase() + text.slice(1)

// The weeks from today to the last day a reservation can be collected on, Monday first; the days outside are disabled.
// One day is in the tab order, the arrows move the choice by a day or a week.
export default function ReserveCalendar({ id, value, onChange, invalid = false }: {
  id: string,
  value: string,
  onChange: (value: string) => void,
  invalid?: boolean,
}) {
  const buttons = useRef<Map<string, HTMLButtonElement>>(new Map())

  const first = moment(moscowToday(), ISO)
  const last = first.clone().add(RESERVE_DAYS - 1, 'days')
  const start = first.clone().startOf('isoWeek')
  const end = last.clone().endOf('isoWeek')

  const days: moment.Moment[] = []
  for (const day = start.clone(); day.isSameOrBefore(end, 'day'); day.add(1, 'day'))
    days.push(day.clone())

  const inRange = (day: moment.Moment) => day.isBetween(first, last, 'day', '[]')

  const months = first.month() === last.month()
    ? capitalize(first.format('MMMM YYYY'))
    : capitalize(first.format(first.year() === last.year() ? 'MMMM' : 'MMMM YYYY')) + ' — ' + last.format('MMMM YYYY')

  const handleKeyDown = (event: KeyboardEvent<HTMLButtonElement>) => {
    const steps: Record<string, number> = { ArrowLeft: -1, ArrowRight: 1, ArrowUp: -7, ArrowDown: 7 }
    const step = steps[event.key]
    if (step === undefined)
      return
    event.preventDefault()
    const day = moment(value, ISO).add(step, 'days')
    if (!inRange(day))
      return
    const key = day.format(ISO)
    onChange(key)
    buttons.current.get(key)?.focus()
  }

  return (
    <div id={id} role="group" aria-label="Дата получения"
      className={`rounded-md border p-2 ${invalid ? 'border-danger' : 'border-gray-400'}`}>
      <div className="mb-1 text-center text-sm font-medium text-heading">{months}</div>
      <div className="grid grid-cols-7 gap-1 text-center">
        {moment.weekdaysMin(true).map((weekday) => (
          <div key={weekday} className="py-1 text-xs text-muted" aria-hidden="true">{weekday}</div>
        ))}
        {days.map((day) => {
          const key = day.format(ISO)
          const enabled = inRange(day)
          const selected = key === value
          const today = day.isSame(first, 'day')
          const state = selected
            ? 'bg-amaranth text-white'
            : enabled
              ? 'text-heading hover:bg-secondary'
              : 'text-gray-400'
          return (
            <button
              key={key}
              type="button"
              ref={(element) => {
                if (element)
                  buttons.current.set(key, element)
                else
                  buttons.current.delete(key)
              }}
              className={`relative flex h-11 flex-col items-center justify-center rounded-md text-sm leading-tight transition-colors focus-visible:ring-3 focus-visible:ring-amaranth/25 focus-visible:outline-none disabled:cursor-default ${state}`}
              disabled={!enabled}
              tabIndex={selected ? 0 : -1}
              aria-pressed={selected}
              aria-label={day.format('D MMMM, dddd') + (today ? ', сегодня' : '')}
              onClick={() => onChange(key)}
              onKeyDown={handleKeyDown}>
              {day.format('D')}
              {/* where a new month starts after today */}
              {day.date() === 1 && day.isAfter(first, 'day') && <span className="block text-[.625rem] leading-none">{day.format('MMM')}</span>}
              {today && <span className={`absolute bottom-1 left-1/2 size-1 -translate-x-1/2 rounded-full ${selected ? 'bg-white' : 'bg-amaranth'}`} aria-hidden="true" />}
            </button>
          )
        })}
      </div>
    </div>
  )
}
