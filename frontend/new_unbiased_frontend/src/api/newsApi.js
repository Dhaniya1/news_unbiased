function resolveApiBaseUrl() {
  if (process.env.REACT_APP_API_URL) {
    return process.env.REACT_APP_API_URL.replace(/\/+$/, '');
  }
  if (process.env.NODE_ENV === 'development') {
    return 'http://127.0.0.1:8000';
  }
  return '';
}

const API_BASE_URL = resolveApiBaseUrl();

function formatApiErrorDetail(detail) {
  if (typeof detail === 'string' && detail.trim()) {
    return detail;
  }
  if (Array.isArray(detail) && detail.length > 0) {
    return detail
      .map((item) => (item && item.msg ? item.msg : JSON.stringify(item)))
      .join('; ');
  }
  return null;
}

async function requestJson(url, options) {
  const response = await fetch(url, {
    ...options,
    headers: {
      Accept: 'application/json',
      ...(options && options.headers ? options.headers : {}),
    },
  });

  let data = null;
  try {
    data = await response.json();
  } catch (err) {
    data = null;
  }

  if (!response.ok) {
    const detail = data && formatApiErrorDetail(data.detail);
    throw new Error(detail || `Request failed with status ${response.status}.`);
  }

  return data;
}

export async function searchArticles({ query, skip = 0, limit = 20, signal } = {}) {
  const params = new URLSearchParams({
    query: String(query ?? ''),
    skip: String(skip),
    limit: String(limit),
  });

  return requestJson(`${API_BASE_URL}/search?${params.toString()}`, {
    method: 'GET',
    signal,
  });
}

export async function analyzeArticle({ articleId, force = false, signal } = {}) {
  const query = force ? '?force=true' : '';
  return requestJson(
    `${API_BASE_URL}/articles/${encodeURIComponent(articleId)}/analyze${query}`,
    {
      method: 'POST',
      signal,
    }
  );
}

export async function fetchArticleImages({ ids, signal } = {}) {
  if (!Array.isArray(ids) || ids.length === 0) {
    return { images: {} };
  }
  const params = new URLSearchParams({ ids: ids.join(',') });
  return requestJson(`${API_BASE_URL}/articles/images?${params.toString()}`, {
    method: 'GET',
    signal,
  });
}
