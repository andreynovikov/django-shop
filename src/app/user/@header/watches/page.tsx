import { Metadata } from 'next'

import { PageTitle } from '@/components/layout/page-content-wrapper'

const title = 'Хочу дешевле'

export const metadata: Metadata = {
  title,
}

export default function PriceWatchesHeader() {
  return <PageTitle title={title} breadcrumbs={[{ label: 'Личный кабинет', href: '/user/profile/' }]} dark />
}
