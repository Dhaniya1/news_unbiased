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
    credentials: 'omit',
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
    const error = new Error(detail || `Request failed with status ${response.status}.`);
    error.status = response.status;
    throw error;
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

export async function analyzeArticle({
  articleId,
  force = false,
  token = null,
  signal,
} = {}) {
  const query = force ? '?force=true' : '';
  const headers = token ? { Authorization: `Bearer ${token}` } : {};
  return requestJson(
    `${API_BASE_URL}/articles/${encodeURIComponent(articleId)}/analyze${query}`,
    {
      method: 'POST',
      headers,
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

export async function signupUser({ name, email, password } = {}) {
  return requestJson(`${API_BASE_URL}/auth/signup`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ name: name || '', email, password }),
  });
}

export async function loginUser({ email, password } = {}) {
  return requestJson(`${API_BASE_URL}/auth/login`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ email, password }),
  });
}

export async function fetchCurrentUser({ token, signal } = {}) {
  return requestJson(`${API_BASE_URL}/auth/me`, {
    method: 'GET',
    headers: { Authorization: `Bearer ${token}` },
    signal,
  });
}

export async function saveGoogleApiKey({ token, googleApiKey } = {}) {
  return requestJson(`${API_BASE_URL}/auth/api-key`, {
    method: 'PUT',
    headers: {
      'Content-Type': 'application/json',
      Authorization: `Bearer ${token}`,
    },
    body: JSON.stringify({ google_api_key: googleApiKey }),
  });
}

export async function deleteGoogleApiKey({ token } = {}) {
  return requestJson(`${API_BASE_URL}/auth/api-key`, {
    method: 'DELETE',
    headers: { Authorization: `Bearer ${token}` },
  });
}
