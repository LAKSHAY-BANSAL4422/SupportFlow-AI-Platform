import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import { BrowserRouter } from 'react-router-dom';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { Toaster } from 'sonner';
import App from './App';
import { refresh } from './lib/api';
import { loadMe } from './lib/session';
import { useAuth } from './stores/auth';
import './index.css';

const queryClient = new QueryClient({ defaultOptions: { queries: { staleTime: 15_000, retry: 1, refetchOnWindowFocus: false } } });

useAuth.subscribe((state, previous) => {
  if (previous.user && state.user?.id !== previous.user.id) queryClient.clear();
});

async function restoreSession() {
  if (await refresh()) {
    try {
      await loadMe();
    } catch {
      useAuth.getState().logout();
    }
  }
}

const root = createRoot(document.getElementById('root')!);
void restoreSession().then(() => root.render(
  <StrictMode>
    <QueryClientProvider client={queryClient}>
      <BrowserRouter>
        <App />
        <Toaster position="top-right" richColors closeButton />
      </BrowserRouter>
    </QueryClientProvider>
  </StrictMode>,
));
