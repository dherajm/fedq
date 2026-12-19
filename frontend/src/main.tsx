import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import { createBrowserRouter, RouterProvider } from 'react-router-dom'
import Layout from './components/Layout'
import './index.css'
import Benchmark from './pages/Benchmark'
import Catalog from './pages/Catalog'
import Compare from './pages/Compare'
import HistoryPage from './pages/History'
import Overview from './pages/Overview'
import SourceDetail from './pages/SourceDetail'
import Sources from './pages/Sources'
import Workspace from './pages/Workspace'

const client = new QueryClient({ defaultOptions: { queries: { refetchOnWindowFocus: false, retry: 1 } } })

const router = createBrowserRouter([
  {
    path: '/',
    element: <Layout />,
    children: [
      { index: true, element: <Overview /> },
      { path: 'sources', element: <Sources /> },
      { path: 'sources/:id', element: <SourceDetail /> },
      { path: 'catalog', element: <Catalog /> },
      { path: 'catalog/:id', element: <Catalog /> },
      { path: 'query', element: <Workspace /> },
      { path: 'compare', element: <Compare /> },
      { path: 'benchmark', element: <Benchmark /> },
      { path: 'history', element: <HistoryPage /> },
    ],
  },
])

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <QueryClientProvider client={client}>
      <RouterProvider router={router} />
    </QueryClientProvider>
  </StrictMode>,
)
