'use client'

import { useMemo } from 'react'

import type { LngLat } from '@yandex/ymaps3-types'

import { MapMarker, MarkerPin, MarkersMap } from '@/components/map'
import { buttonClass } from '@/components/ui/button'

import { CdekPoint } from '@/lib/types'

import type { CdekPointsMap } from './cdek'

// CDEK's green, with a parcel inside
const PIN: MarkerPin = { icon: '/i/checkout/cdek-point.svg', color: '#1ab248' }

const located = (point: CdekPoint): point is CdekPoint & { latitude: number, longitude: number } =>
  point.latitude !== null && point.longitude !== null

// The points on a Yandex map, for the storefronts that have maps (components/map.tsx); the chosen point is in focus
export const CdekMap: CdekPointsMap = ({ points, selected, onSelect }) => {
  const markers = useMemo<MapMarker[]>(() => points.filter(located).map((point, index) => ({
    id: index,
    coordinates: [point.longitude, point.latitude],
    pin: PIN,
    title: point.name,
    balloon: (
      <>
        <h6 className="mb-1 text-sm leading-[1.2] font-medium">{point.address || point.name}</h6>
        <div className="mb-1">{point.name}</div>
        {point.work_time && <div className="mb-2 text-muted">{point.work_time}</div>}
        <button type="button" className={buttonClass({ size: 'sm' })} onClick={() => onSelect(point.code)}>
          {point.code === selected ? 'Выбран' : 'Выбрать'}
        </button>
      </>
    ),
  })), [points, selected, onSelect])

  const focusPoints = useMemo<LngLat[]>(() => {
    const chosen = points.find(point => point.code === selected)
    return (chosen && located(chosen) ? [chosen] : points.filter(located)).map(point => [point.longitude, point.latitude])
  }, [points, selected])

  return <MarkersMap markers={markers} focusPoints={focusPoints} />
}
