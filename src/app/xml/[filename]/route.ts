import path from 'path'
import ejs from 'ejs'
import sanitizeHtml from 'sanitize-html'

import { flattenCategoryTree, getCategoryDescendants } from '@/lib/categories'
import { HttpError, loadCategories, loadCurrentSite, loadProducts } from '@/lib/queries'
import { retriveIntegrationByUtm, retriveIntegrationProducts } from '@/lib/queries'
import { productImage } from '@/lib/product-image'
import { CategoryTree, CategoryTreeItem, Integration, IntegrationProduct, ProductInfo } from '@/lib/types'

export const revalidate = 3600
export const dynamic = 'error'

const rootDirectory = process.cwd()
// Feeds of the site's own products, rendered with the template of the same name; any other name is an integration's
const globalXmls = [
  'products',
  'search',
]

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

export async function GET(request: Request, { params }: RouteContext<'/xml/[filename]'>) {
  const { filename } = await params
  const utm = path.parse(filename).name

  let integration: Integration | undefined
  let products: IntegrationProduct[] | ProductInfo[]
  let templateName = utm

  try {
    const site = await loadCurrentSite()
    // Custom feed names are integration UTM sources. Django selects the template for each one.
    if (!globalXmls.includes(utm)) {
      integration = await retriveIntegrationByUtm(utm)
      if (!integration.enabled || !integration.output_template)
        return Response.json({ error: 'Not found' }, { status: 404 })
      templateName = integration.output_template
    }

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
        for_xml: true,
        enabled: true,
        price: [0, 10000000],
        in_category: categories.map(category => category.id),
        variations: '',
      }
      const pageSize = 100
      const order = 'id'
      let currentPage = 1
      while (true) {
        const productsPage = await loadProducts(currentPage, pageSize, filters, order)
        // The templates, which SEO edits on the server, print the image's URL
        products.push(...productsPage.results.map(product => ({ ...product, image: productImage(product.image)?.src })))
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
      utm_source: utm,
      site,
      integration,
      categories,
      products,
      getTopCategories,
      getCategoryDescendants,
      stripTags,
    }
    const template = path.join(rootDirectory, 'templates', 'xml', `${templateName}.ejs`)
    const xml = await ejs.renderFile(template, data, { rmWhitespace: true })

    return new Response(
      xml,
      {
        headers: {
          'Content-Type': 'text/xml',
        },
      })
  } catch (error) {
    console.error(error)
    if (error instanceof HttpError || (error instanceof Error && 'code' in error && error.code === 'ENOENT'))
      return Response.json({ error: 'Not found' }, { status: 404 })
    else
      return Response.json({ error: 'Internal Server Error' }, { status: 500 })
  }
}

// No feed is rendered at build time: the templates are mounted on the server, so that they can be edited without a new
// build, and the build has none or outdated ones. Each feed is rendered on its first request and then cached.
export async function generateStaticParams() {
  return []
}
