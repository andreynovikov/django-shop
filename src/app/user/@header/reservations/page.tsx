import { Metadata } from 'next'

import { PageTitle } from '@/components/layout/page-content-wrapper'

const title = 'Резервы'

export const metadata: Metadata = {
  title,
}

export default function ReservationsHeader() {
  return <PageTitle title={title} breadcrumbs={[{ label: 'Личный кабинет', href: '/user/profile/' }]} dark />
}
