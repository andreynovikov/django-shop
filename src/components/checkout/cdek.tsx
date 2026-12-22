'use client'

import { ComponentType, useMemo, useState } from 'react'
import Link from 'next/link'
import { useQuery } from '@tanstack/react-query'

import { buttonClass } from '@/components/ui/button'
import { Alert } from '@/components/ui/alert'
import { checkClass, checkInputClass, checkLabelClass, feedbackClass, inputClass, labelClass } from '@/components/ui/form'
import { LoadError } from '@/components/load-error'
import { Loading } from '@/components/loading'

import { useDebounce } from '@/lib/debounce'
import { FieldErrors } from '@/lib/errors'
import { orderKeys, loadCdekCities, loadCdekPoints } from '@/lib/queries'
import { CdekCity, CdekMode, CdekPoint, Order } from '@/lib/types'

import { checkoutPath } from './order'

// Where CDEK brings the order: the city, by CDEK's code, and a pickup point or parcel locker, or the door
export interface CdekState {
  city: CdekCity | null
  mode: CdekMode
  point: string
}

// A map of the points that a storefront with maps passes to the shipping step: clicking a point chooses it
export type CdekPointsMap = ComponentType<{ points: CdekPoint[], selected: string, onSelect: (code: string) => void }>

const MODES: { mode: CdekMode, label: string, none: string }[] = [
  { mode: 'office', label: 'Пункт выдачи', none: 'В этом городе нет пунктов выдачи СДЭК, выберите постамат или доставку до двери' },
  { mode: 'postamat', label: 'Постамат', none: 'В этом городе нет постаматов СДЭК, выберите пункт выдачи или доставку до двери' },
  { mode: 'door', label: 'До двери', none: '' },
]

// Above this many points, a field narrows the list down by the address or name
const POINTS_TO_FILTER = 6

export function initialCdekState(order: Order): CdekState {
  const shipment = order.shipment
  if (shipment && shipment.mode && shipment.city_code)
    return { city: { code: shipment.city_code, name: shipment.city }, mode: shipment.mode, point: shipment.point_code }
  return { city: null, mode: 'office', point: '' }
}

function Feedback({ messages }: { messages?: string[] }) {
  return messages?.map((message, index) => <div className={feedbackClass} key={index}>{message}</div>)
}

// The city by its name, as CDEK knows it: the buyer types the beginning and picks one of CDEK's cities
function CitySearch({ order, onChoose }: { order: Order, onChoose: (city: CdekCity) => void }) {
  const [query, setQuery] = useState(order.city)
  const search = useDebounce(query.trim(), 300)

  const { data: cities, error, refetch, isFetching } = useQuery({
    queryKey: orderKeys.cdekCities(order.id, search.toLowerCase()),
    queryFn: () => loadCdekCities(order.id, search),
    enabled: search.length >= 2,
    staleTime: Infinity,
  })

  return (
    <>
      <input type="text" className={inputClass()} id="cdek-city-input" value={query} autoComplete="off"
        placeholder="Начните вводить название" onChange={(e) => setQuery(e.target.value)} />
      {search.length >= 2 && (
        error ? (
          <LoadError className="mt-3" error={error} retry={() => refetch()} />
        ) : cities === undefined ? (
          isFetching && <Loading className="mt-3" />
        ) : cities.length === 0 ? (
          <div className="mt-2 text-sm text-muted">СДЭК не знает такого города, проверьте название</div>
        ) : (
          <ul className="mt-2 rounded-md border border-gray-300 text-sm" aria-label="Города СДЭК">
            {cities.map(city => (
              <li key={city.code} className="border-b border-gray-300 last:border-b-0">
                <button type="button" className="block w-full px-4 py-2 text-start hover:bg-black/5" onClick={() => onChoose(city)}>
                  {city.name}
                </button>
              </li>
            ))}
          </ul>
        )
      )}
    </>
  )
}

function PointList({ order, value, onChange, map: Map }: {
  order: Order,
  value: CdekState & { city: CdekCity, mode: Exclude<CdekMode, 'door'> },
  onChange: (point: string) => void,
  map?: CdekPointsMap,
}) {
  const [filter, setFilter] = useState('')

  const { data: points, error, refetch } = useQuery({
    queryKey: orderKeys.cdekPoints(order.id, value.city.code, value.mode),
    queryFn: () => loadCdekPoints(order.id, value.city.code, value.mode),
    staleTime: 10 * 60 * 1000,
  })

  const shown = useMemo(() => {
    const words = filter.toLowerCase().split(/\s+/).filter(Boolean)
    return (points ?? []).filter(point => {
      const text = `${point.name} ${point.address} ${point.code}`.toLowerCase()
      return point.code === value.point || words.every(word => text.includes(word))
    })
  }, [points, filter, value.point])

  if (error)
    return <LoadError error={error} retry={() => refetch()} />
  if (points === undefined)
    return <Loading className="my-4 text-center" />
  if (points.length === 0)
    return <Alert variant="info" className="text-sm">{MODES.find(mode => mode.mode === value.mode)?.none}</Alert>

  return (
    <>
      {Map && (
        <div className="relative mb-3 h-72 overflow-hidden rounded-lg">
          <Map points={shown} selected={value.point} onSelect={onChange} />
        </div>
      )}
      {points.length > POINTS_TO_FILTER && (
        <div className="mb-3">
          <label className="sr-only" htmlFor="cdek-point-filter">Найти пункт</label>
          <input type="search" className={inputClass()} id="cdek-point-filter" value={filter}
            placeholder="Улица или название" onChange={(e) => setFilter(e.target.value)} />
        </div>
      )}
      <div role="radiogroup" aria-label={value.mode === 'office' ? 'Пункты выдачи' : 'Постаматы'}
        className="max-h-96 overflow-y-auto rounded-md border border-gray-300">
        {shown.map(point => (
          <label key={point.code} className={`block cursor-pointer border-b border-gray-300 px-4 py-3 text-sm last:border-b-0 ${point.code === value.point ? 'bg-black/5' : 'hover:bg-black/[.03]'}`}>
            <span className={checkClass()}>
              <input type="radio" name="cdek-point" className={checkInputClass()} value={point.code}
                checked={point.code === value.point} onChange={() => onChange(point.code)} />
              <span className="font-medium">{point.address || point.name}</span>
              <span className="block text-muted">{point.name}{point.work_time && <>, {point.work_time}</>}</span>
              {point.note && <span className="block text-xs text-muted">{point.note}</span>}
            </span>
          </label>
        ))}
        {shown.length === 0 && <div className="px-4 py-3 text-sm text-muted">Ничего не найдено</div>}
      </div>
    </>
  )
}

// CDEK's part of the shipping step: the city, then a pickup point, a parcel locker or the door. No price and no time
// of delivery: the managers agree on them.
export function CdekChoice({ order, value, onChange, errors, map }: {
  order: Order,
  value: CdekState,
  onChange: (value: CdekState) => void,
  errors: FieldErrors,
  map?: CdekPointsMap,
}) {
  const [searching, setSearching] = useState(value.city === null)

  return (
    <div className="mt-4">
      <div className="mb-4">
        <label className={labelClass} htmlFor="cdek-city-input">Город доставки:</label>
        {value.city !== null && !searching ? (
          <div className="flex flex-wrap items-baseline gap-x-3">
            <span className="font-medium">{value.city.name}</span>
            <button type="button" className={buttonClass({ variant: 'link', size: 'flush' })} onClick={() => setSearching(true)}>
              Изменить
            </button>
          </div>
        ) : (
          <CitySearch order={order} onChoose={(city) => {
            onChange({ ...value, city, point: '' })
            setSearching(false)
          }} />
        )}
        <Feedback messages={errors.city_code} />
      </div>

      {value.city !== null && !searching && (
        <>
          <div className="mb-3" role="radiogroup" aria-label="Куда доставить">
            {MODES.map(({ mode, label }) => (
              <label key={mode} className={checkClass({ inline: true })}>
                <input type="radio" name="cdek-mode" className={checkInputClass()} value={mode}
                  checked={value.mode === mode} onChange={() => onChange({ ...value, mode, point: '' })} />
                <span className={checkLabelClass}>{label}</span>
              </label>
            ))}
            <Feedback messages={errors.mode} />
          </div>
          {value.mode === 'door' ? (
            order.address ? (
              <p className="mb-0 text-sm">
                Курьер СДЭК привезёт заказ по адресу: {value.city.name}, {order.address}.{" "}
                <Link href={checkoutPath('details', order.id)}>Изменить адрес</Link>
              </p>
            ) : (
              <Alert variant="warning" className="mb-0 text-sm">
                Для доставки до двери <Link href={checkoutPath('details', order.id)}>укажите адрес</Link>.
              </Alert>
            )
          ) : (
            <PointList order={order} value={{ ...value, city: value.city, mode: value.mode }} map={map}
              onChange={(point) => onChange({ ...value, point })} />
          )}
          <Feedback messages={errors.point_code} />
        </>
      )}
    </div>
  )
}
