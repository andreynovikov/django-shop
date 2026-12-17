import { access } from 'fs/promises'
import path from 'path'
import ejs from 'ejs'
import sanitizeHtml from 'sanitize-html'

import { flattenCategoryTree, getCategoryDescendants } from '@/lib/categories'
import { HttpError, loadCategories, loadCurrentSite, loadFeedProducts } from '@/lib/queries'
import { retriveIntegrationByCode, retriveIntegrationProducts } from '@/lib/queries'
import { CategoryTree, CategoryTreeItem, Integration, IntegrationProduct } from '@/lib/types'

export const revalidate = 3600
export const dynamic = 'error'

const rootDirectory = process.cwd()
// Feeds of the site's own products, rendered with the template of the same name; any other name is an integration's
const globalXmls = [
  'products',
  'search',
]
// A feed's file: an integration's code, at most 20 characters in the backend, or a name above, then .xml. Other
// names are answered at once, before any request to the backend.
const feedFilename = /^([\w-]{1,20})\.xml$/
// An integration's output_template, the name of a file in templates/xml
const templateName = /^[\w-]+$/

function notFound() {
  return Response.json({ error: 'Not found' }, { status: 404 })
}

async function exists(file: string) {
  try {
    await access(file)
    return true
  } catch (error) {
    if (error instanceof Error && 'code' in error && error.code === 'ENOENT')
      return false
    throw error
  }
}

function stripTags(html: string) {
  return sanitizeHtml(html, { allowedTags: [], allowedAttributes: {} })
}

// The products feed lists only root categories, so each descendant must resolve to its root ID.
function topCategoryMap(categories: CategoryTree) {
  const map = new Map<number, CategoryTreeItem>()
  for (const category of categories) {
    const { children, ...categoryWithoutChildren } = category
    if (children) {
      flattenCategoryTree(categoryWithoutChildren, [category.slug], children).forEach(child => {
        map.set(child.id, categoryWithoutChildren)
      })
    }
    map.set(category.id, categoryWithoutChildren)
  }
  return map
}

// Only a feed that doesn't exist answers 404. Any other failure, such as a backend error, is thrown: Next then keeps the
// last good feed and tries again on a later request, and a feed not cached yet answers 500, which isn't cached. A 404
// or 500 response would be cached in place of the feed until revalidate runs out.
export async function GET(request: Request, { params }: RouteContext<'/xml/[filename]'>) {
  const { filename } = await params
  const code = feedFilename.exec(filename)?.[1]
  if (!code)
    return notFound()

  let integration: Integration | undefined
  let products: IntegrationProduct[]
  let template = code

  const site = await loadCurrentSite()
  // Custom feed names are integration codes. Django selects the template for each one.
  if (!globalXmls.includes(code)) {
    integration = await retriveIntegrationByCode(code).catch(error => {
      if (error instanceof HttpError && error.status === 404)
        return undefined
      throw error
    })
    if (!integration?.enabled || !integration.output_template || !templateName.test(integration.output_template))
      return notFound()
    template = integration.output_template
  }
  const templateFile = path.join(rootDirectory, 'templates', 'xml', `${template}.ejs`)
  if (!await exists(templateFile))
    return notFound()

  // The site's top categories marked for feeds, with their subcategories
  const categories = integration?.output_skip_categories ? [] : await loadCategories({ feed: true })
  const categoryMap = topCategoryMap(categories)

  if (integration) {
    // The backend picks them by the integration's settings, with stock only when the integration outputs it
    products = await retriveIntegrationProducts(integration.id)
  } else {
    products = []
    // Every enabled product in those categories without variations, page by page
    const filters = {
      enabled: true,
      price: [0, 10000000],
      in_category: categories.map(category => category.id),
      variations: '',
    }
    const pageSize = 100
    const order = 'id'
    let currentPage = 1
    while (true) {
      const productsPage = await loadFeedProducts(currentPage, pageSize, filters, order)
      products.push(...productsPage.results)
      if (productsPage.totalPages <= currentPage)
        break;
      currentPage++
    }
  }

  const getTopCategories = (categories: number[]) => {
    const topCategories = categories.map(category => categoryMap.get(category)).filter(category => category !== undefined)
    return [...new Set(topCategories)]
  }

  const data = {
    utm_source: code,  // of the feed's product links, which name the integration
    site,
    integration,
    categories,
    products,
    getTopCategories,
    getCategoryDescendants,
    stripTags,
  }
  const xml = await ejs.renderFile(templateFile, data, { rmWhitespace: true })

  return new Response(
    xml,
    {
      headers: {
        'Content-Type': 'text/xml',
      },
    })
}

// No feed is rendered at build time: the templates are mounted on the server, so that they can be edited without a new
// build, and the build has none or outdated ones. Each feed is rendered on its first request and then cached.
export async function generateStaticParams() {
  return []
}
