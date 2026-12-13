import { NextRequest } from 'next/server'
import { revalidatePath, revalidateTag } from 'next/cache'

import { localPath } from '@/lib/local-path'
import { apiFetch } from '@/lib/queries'
import { AnonymousUser, User } from '@/lib/types'

type RevalidationRequest = {
  secret: string
  // tags of the data that changed, see lib/queries/cache-tags.ts
  tags: string[]
  // stale-while-revalidate: the next visit gets the page as it was and has it rendered again; otherwise it waits
  background?: boolean
}

type RevalidationResponse = {
  revalidated: boolean
  message?: string
}

const respond = (body: RevalidationResponse, status = 200) => Response.json(body, { status })

// The backend posts the tags of the data that changed, the pages that used them are rendered again. Django's
// revalidate_nextjs task sends them in batches of up to 500 tags, with the site profile's revalidation token as the
// secret (so it must equal REVALIDATION_TOKEN), and retries while this route answers 5xx or can't be reached.
export async function POST(request: Request) {
  const data = await request.json().catch(() => undefined) as RevalidationRequest | undefined
  if (!data)
    return respond({ revalidated: false, message: 'Parameters missing' }, 400)

  if (!process.env.REVALIDATION_TOKEN || data.secret !== process.env.REVALIDATION_TOKEN) {
    return respond({ revalidated: false, message: 'Invalid token' }, 401)
  }

  if (!Array.isArray(data.tags))
    return respond({ revalidated: false, message: 'Parameters missing' }, 400)

  const tags = data.tags.filter(tag => typeof tag === 'string' && tag.length > 0)
  console.log('Revalidating', data.background ? 'in the background' : 'at once', tags)
  for (const tag of tags)
    revalidateTag(tag, data.background ? 'max' : { expire: 0 })
  return respond({ revalidated: true })
}

// Staff open /api/revalidate/?path=/catalog/sewing/ to have the page rendered again and see it, with &all every page
// of the site. Next keeps pages under their route files, not their urls, so a part of the site can't be asked for:
// /catalog/sewing/2/ is a page of its own. Django tells from the session cookie who it is.
export async function GET(request: NextRequest) {
  // Staff type or bookmark the URL. A request that a page of another site makes in their browser, through an image or
  // a link, carries their session too, and could have the whole site rendered again and again.
  const fetchSite = request.headers.get('sec-fetch-site')
  if (fetchSite && fetchSite !== 'same-origin' && fetchSite !== 'none')
    return respond({ revalidated: false, message: 'Cross-site request' }, 403)

  const all = request.nextUrl.searchParams.has('all')
  // a path of this site only, the answer redirects to it
  const path = localPath(request.nextUrl.searchParams.get('path') || (all ? '/' : null), request.nextUrl.origin)
  if (!path)
    return respond({ revalidated: false, message: 'Path missing' }, 400)

  const user = await apiFetch<AnonymousUser | User>('users/current/', {
    headers: { cookie: request.headers.get('cookie') ?? '' },
    cache: 'no-store',
  }).catch(() => undefined)
  if (!user || user.is_anonymous || !user.is_staff)
    return respond({ revalidated: false, message: 'Staff only' }, 403)

  if (all) {
    revalidatePath('/', 'layout') // the root layout is in every page
  } else {
    // pages are cached under the path as it was requested, which encodes letters other than Latin; localPath() has
    // encoded them, the query and fragment select no page of their own
    const pathname = path.replace(/[?#].*$/, '')
    const variants = new Set([pathname])
    try {
      variants.add(decodeURI(pathname))
    } catch {
      // a malformed escape, the path as it is
    }
    for (const variant of variants)
      revalidatePath(variant)
  }
  console.log('Revalidated by user', user.id, all ? 'every page' : path)

  return new Response(null, { status: 303, headers: { location: path, 'cache-control': 'no-store' } })
}
