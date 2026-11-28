/** A development-only adapter; production keeps its strict same-origin checks. */
export function devBackendOrigin(value = 'http://127.0.0.1:8774') {
  const match = typeof value === 'string' && value.match(/^http:\/\/127\.0\.0\.1:([1-9][0-9]{0,4})\/?$/);
  if (!match || Number(match[1]) > 65535) {
    throw new Error('BREEZE_DEV_BACKEND 必须是带明确端口的 http://127.0.0.1 本机地址。');
  }
  return 'http://127.0.0.1:' + match[1];
}

export function createDevProxy(value) {
  const target = devBackendOrigin(value);
  const targetHost = target.slice('http://'.length);
  return {
    target,
    changeOrigin:false,
    configure(proxy) {
      proxy.on('proxyReq', (upstream, request) => {
        const socket = request.socket;
        const explicitHost = '127.0.0.1:' + socket.localPort;
        const expected = new URL('http://' + explicitHost);
        const host = request.headers.host;
        const origin = request.headers.origin;
        const local = socket.localAddress === '127.0.0.1';
        const matchingHost = host === explicitHost || host === expected.host;
        const matchingOrigin = origin === undefined || origin === expected.origin;
        if (!local || !matchingHost || !matchingOrigin) {
          // Keep invalid requests invalid even if their forged Host happens to
          // equal the backend address. The production handler returns its 403.
          upstream.setHeader('host','rejected.invalid');
          return;
        }
        upstream.setHeader('host',targetHost);
        if (origin !== undefined) upstream.setHeader('origin',target);
        // Sec-Fetch-Site is deliberately retained for the backend's own check.
      });
    },
  };
}
