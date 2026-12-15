import { NextRequest } from 'next/server'
import { redirect } from 'next/navigation'

export async function GET(request: NextRequest, { params }: RouteContext<'/products/[code]/video'>) {
  // Printed QR codes lead here (the backend's Product.video_qr_svg), and the browser follows the redirect to the
  // public API host. Unlike pages, route handlers get their params decoded.
  const { code } = await params
  redirect(`https://api.sewing-world.ru/api/v0/products/${encodeURIComponent(code)}/video/`)
}