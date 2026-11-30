export async function mountExtension(kind, context) {
  const base = new URL(context.api, document.baseURI);
  const response = await fetch(new URL('extension', base), {
    headers: { 'X-Softhead-Audio': '1' }, cache: 'no-store', signal: AbortSignal.timeout(3000),
  });
  if (!response.ok) throw new Error('无法读取扩展配置');
  const descriptor = await response.json();
  if (!descriptor.client) return null;
  for (const name of [descriptor.client, descriptor.stylesheet].filter(Boolean)) {
    if (!/^[a-zA-Z0-9_.-]+$/.test(name)) throw new Error('扩展资源地址无效');
  }
  if (descriptor.stylesheet) {
    const link = document.createElement('link');
    link.rel = 'stylesheet'; link.href = new URL(descriptor.stylesheet, base).href;
    document.head.append(link);
  }
  const extension = await import(new URL(descriptor.client, base).href);
  return extension.mount(kind, context);
}
