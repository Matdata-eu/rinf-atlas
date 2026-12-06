import { defineConfig, loadEnv } from 'vite';

export default defineConfig(({ mode }) => {
  const env = { ...loadEnv(mode, process.cwd(), 'VITE_'), ...process.env };
  const target = env.VITE_API_PROXY || 'http://localhost:8079';
  // TripleTrail's map API, which the browser reads under /tt/{env}/ (TripleTrail runs with
  // --base-path /tt, as in docker-compose.yml and nginx.conf).
  const tt = env.VITE_TT_PROXY || 'http://localhost:7878';
  const proxy = {
    '/api': { target, changeOrigin: true },
    // TripleTrail answers at its root (--base-path only names /tt in its links), as nginx.conf strips it
    '/tt': { target: tt, changeOrigin: true, rewrite: (p: string) => p.replace(/^\/tt/, '') },
  };
  return {
    define: { __APP_VERSION__: JSON.stringify(process.env.APP_VERSION || process.env.npm_package_version || 'dev') },
    server: { proxy },
    preview: { proxy },
    build: { chunkSizeWarningLimit: 1500 },
  };
});
