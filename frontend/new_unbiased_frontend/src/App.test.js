import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import App from './App';

describe('News Unbiased search integration', () => {
  beforeEach(() => {
    jest.restoreAllMocks();
    window.localStorage.clear();
  });

  test('switches between light and dark mode and persists preference', () => {
    render(<App />);

    const appRoot = document.querySelector('.App');
    expect(appRoot).toHaveAttribute('data-theme', 'light');

    const toggle = screen.getByRole('button', { name: /switch to dark mode/i });
    fireEvent.click(toggle);

    expect(appRoot).toHaveAttribute('data-theme', 'dark');
    expect(document.documentElement).toHaveAttribute('data-theme', 'dark');
    expect(window.localStorage.getItem('news_unbiased_theme')).toBe('dark');

    fireEvent.click(screen.getByRole('button', { name: /switch to light mode/i }));
    expect(appRoot).toHaveAttribute('data-theme', 'light');
    expect(window.localStorage.getItem('news_unbiased_theme')).toBe('light');
  });

  test('validates blank query without calling fetch and hides per-page selector', () => {
    const fetchSpy = jest.spyOn(global, 'fetch');
    render(<App />);

    expect(
      screen.getByText(/read every headline with context/i)
    ).toBeInTheDocument();
    expect(screen.getByAltText('News Unbiased logo')).toBeInTheDocument();
    expect(screen.queryByLabelText(/per page/i)).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: /^search$/i }));

    expect(screen.getByRole('alert')).toHaveTextContent(/please enter a search query/i);
    expect(fetchSpy).not.toHaveBeenCalled();
  });

  test('searches backend with limit=15, renders clickable grid cards, and opens AI summary & bias popup', async () => {
    window.localStorage.setItem('news_unbiased_token', 'jwt-user-token');

    let resolveFetch;
    const fetchPromise = new Promise((resolve) => {
      resolveFetch = resolve;
    });

    const fetchSpy = jest
      .spyOn(global, 'fetch')
      .mockResolvedValueOnce({
        ok: true,
        json: async () => ({
          id: 1,
          name: 'Meera',
          email: 'meera@example.com',
          has_google_api_key: true,
          google_api_key_hint: '••••1234',
        }),
      })
      .mockReturnValueOnce(fetchPromise)
      .mockResolvedValueOnce({
        ok: true,
        json: async () => ({
          article_id: 10,
          summary: 'India posted stronger quarterly manufacturing growth.',
          bias_leaning: 'Center-Left',
          bias_leaning_score: -25,
          bias_score: 28,
          bias_explanation: 'Mostly factual reporting with mild policy framing.',
          key_indicators: ['Official statistics', 'Analyst quotes'],
          analysis_source: 'full_article',
          cached: false,
        }),
      });

    render(<App />);

    await waitFor(() => {
      expect(fetchSpy).toHaveBeenCalledWith(
        '/auth/me',
        expect.objectContaining({ method: 'GET' })
      );
    });

    fireEvent.change(screen.getByLabelText(/search news topics/i), {
      target: { value: 'India' },
    });
    fireEvent.click(screen.getByRole('button', { name: /^search$/i }));

    expect(screen.getByRole('status')).toHaveTextContent(/fetching articles/i);
    expect(fetchSpy).toHaveBeenNthCalledWith(
      2,
      '/search?query=India&skip=0&limit=15',
      expect.objectContaining({ method: 'GET' })
    );

    resolveFetch({
      ok: true,
      json: async () => ({
        query: 'India',
        new_articles_saved: 2,
        total_articles: 2,
        skip: 0,
        limit: 15,
        articles: [
          {
            id: 10,
            title: 'India economy expands - Reuters',
            link: 'https://news.google.com/rss/articles/10',
            published: '2026-12-16T08:30:00Z',
            content: 'Growth update.',
            img_url: 'https://cdn.example.com/india.jpg',
          },
          {
            id: 9,
            title: 'Clean energy investments rise',
            link: 'https://www.bbc.com/news/energy',
            published: '2026-12-15T10:00:00Z',
            content: 'Energy report without embedded image.',
          },
        ],
      }),
    });

    await waitFor(() => {
      expect(screen.getByText('India economy expands - Reuters')).toBeInTheDocument();
    });

    expect(screen.queryByText(/read original article/i)).not.toBeInTheDocument();
    expect(screen.getByText('Reuters')).toBeInTheDocument();
    expect(screen.getByText('bbc.com')).toBeInTheDocument();

    const img = screen.getByRole('img', { name: 'India economy expands - Reuters' });
    expect(img).toHaveAttribute('src', 'https://cdn.example.com/india.jpg');

    fireEvent.click(
      screen.getByRole('button', { name: /india economy expands - reuters/i })
    );

    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    const analysisPane = screen.getByRole('complementary', {
      name: /india economy expands - reuters/i,
    });
    expect(analysisPane).toBeInTheDocument();

    await waitFor(() => {
      expect(
        screen.getByText('India posted stronger quarterly manufacturing growth.')
      ).toBeInTheDocument();
    });

    expect(fetchSpy).toHaveBeenNthCalledWith(
      3,
      '/articles/10/analyze',
      expect.objectContaining({
        method: 'POST',
        headers: expect.objectContaining({
          Authorization: 'Bearer jwt-user-token',
        }),
      })
    );
    expect(screen.getByText(/Center-Left \(-25\)/i)).toBeInTheDocument();
    expect(screen.getByText(/28% \(Low Bias\)/i)).toBeInTheDocument();
    expect(screen.getByText('Official statistics')).toBeInTheDocument();

    const visitButton = screen.getByRole('link', { name: /visit article/i });
    expect(visitButton).toHaveAttribute('href', 'https://news.google.com/rss/articles/10');
    expect(visitButton).toHaveAttribute('target', '_blank');

    fireEvent.click(screen.getByRole('button', { name: /close analysis panel/i }));
    expect(
      screen.queryByRole('complementary', {
        name: /india economy expands - reuters/i,
      })
    ).not.toBeInTheDocument();
  });

  test('paginates with skip and default limit=15', async () => {
    const fetchSpy = jest
      .spyOn(global, 'fetch')
      .mockResolvedValueOnce({
        ok: true,
        json: async () => ({
          query: 'India',
          new_articles_saved: 1,
          total_articles: 25,
          skip: 0,
          limit: 15,
          articles: [
            {
              id: 25,
              title: 'Page 1 article - Example',
              link: 'https://example.com/25',
              published: '2026-12-16T08:00:00Z',
              content: 'Page 1.',
            },
          ],
        }),
      })
      .mockResolvedValueOnce({
        ok: true,
        json: async () => ({
          query: 'India',
          new_articles_saved: 0,
          total_articles: 25,
          skip: 15,
          limit: 15,
          articles: [
            {
              id: 5,
              title: 'Page 2 article - Example',
              link: 'https://example.com/5',
              published: '2026-12-14T08:00:00Z',
              content: 'Page 2.',
            },
          ],
        }),
      });

    render(<App />);

    fireEvent.change(screen.getByLabelText(/search news topics/i), {
      target: { value: 'India' },
    });
    fireEvent.click(screen.getByRole('button', { name: /^search$/i }));

    await waitFor(() => {
      expect(screen.getByText('Page 1 article - Example')).toBeInTheDocument();
    });

    const prevButton = screen.getByRole('button', { name: /previous/i });
    const nextButton = screen.getByRole('button', { name: /next/i });
    expect(prevButton).toBeDisabled();
    expect(nextButton).toBeEnabled();
    expect(screen.getByText(/page 1 of 2/i)).toBeInTheDocument();

    fireEvent.click(nextButton);

    await waitFor(() => {
      expect(screen.getByText('Page 2 article - Example')).toBeInTheDocument();
    });

    expect(fetchSpy).toHaveBeenNthCalledWith(
      2,
      '/search?query=India&skip=15&limit=15',
      expect.objectContaining({ method: 'GET' })
    );
    expect(screen.getByText(/page 2 of 2/i)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /previous/i })).toBeEnabled();
    expect(screen.getByRole('button', { name: /next/i })).toBeDisabled();
  });

  test('renders empty-result and error states with retry', async () => {
    const fetchSpy = jest
      .spyOn(global, 'fetch')
      .mockResolvedValueOnce({
        ok: false,
        status: 500,
        json: async () => ({ detail: 'Database error while retrieving articles.' }),
      })
      .mockResolvedValueOnce({
        ok: true,
        json: async () => ({
          query: 'obscure',
          new_articles_saved: 0,
          total_articles: 0,
          skip: 0,
          limit: 15,
          articles: [],
        }),
      });

    render(<App />);

    fireEvent.change(screen.getByLabelText(/search news topics/i), {
      target: { value: 'obscure' },
    });
    fireEvent.click(screen.getByRole('button', { name: /^search$/i }));

    await waitFor(() => {
      expect(screen.getByRole('alert')).toHaveTextContent(
        'Database error while retrieving articles.'
      );
    });

    fireEvent.click(screen.getByRole('button', { name: /retry/i }));

    await waitFor(() => {
      expect(screen.getByText(/no articles found for/i)).toBeInTheDocument();
    });
    expect(fetchSpy).toHaveBeenCalledTimes(2);
  });

  test('polls background images for articles initially missing img_url', async () => {
    jest.useFakeTimers();

    const fetchSpy = jest
      .spyOn(global, 'fetch')
      .mockResolvedValueOnce({
        ok: true,
        json: async () => ({
          query: 'India',
          new_articles_saved: 1,
          total_articles: 1,
          skip: 0,
          limit: 15,
          articles: [
            {
              id: 77,
              title: 'Delayed image article',
              link: 'https://example.com/77',
              published: '2026-12-16T08:00:00Z',
              content: 'Summary',
              img_url: null,
            },
          ],
        }),
      })
      .mockResolvedValueOnce({
        ok: true,
        json: async () => ({
          images: { 77: 'https://cdn.example.com/77.jpg' },
        }),
      });

    render(<App />);

    fireEvent.click(screen.getByRole('button', { name: 'India' }));

    await waitFor(() => {
      expect(screen.getByText('Delayed image article')).toBeInTheDocument();
    });
    expect(
      screen.queryByRole('img', { name: 'Delayed image article' })
    ).not.toBeInTheDocument();

    jest.advanceTimersByTime(2300);

    await waitFor(() => {
      expect(
        screen.getByRole('img', { name: 'Delayed image article' })
      ).toHaveAttribute('src', 'https://cdn.example.com/77.jpg');
    });

    expect(fetchSpy).toHaveBeenNthCalledWith(
      2,
      '/articles/images?ids=77',
      expect.objectContaining({ method: 'GET' })
    );

    jest.useRealTimers();
  });

  test('account icon lets user create account, save Google API key, and analyze with JWT', async () => {
    const fetchSpy = jest
      .spyOn(global, 'fetch')
      .mockResolvedValueOnce({
        ok: true,
        json: async () => ({
          access_token: 'jwt-token-123',
          token_type: 'bearer',
          user: {
            id: 5,
            name: 'Priya Nair',
            email: 'priya@example.com',
            has_google_api_key: false,
            google_api_key_hint: null,
          },
        }),
      })
      .mockResolvedValueOnce({
        ok: true,
        json: async () => ({
          id: 5,
          name: 'Priya Nair',
          email: 'priya@example.com',
          has_google_api_key: true,
          google_api_key_hint: '••••9876',
        }),
      })
      .mockResolvedValueOnce({
        ok: true,
        json: async () => ({
          query: 'India',
          new_articles_saved: 1,
          total_articles: 1,
          skip: 0,
          limit: 15,
          articles: [
            {
              id: 88,
              title: 'Clean Energy Milestone',
              link: 'https://example.com/88',
              published: '2026-12-16T08:00:00Z',
              content: 'Solar capacity reached a new milestone.',
              img_url: null,
            },
          ],
        }),
      })
      .mockResolvedValueOnce({
        ok: true,
        json: async () => ({
          article_id: 88,
          summary: 'Solar generation grew significantly this quarter.',
          bias_score: 18,
          bias_leaning: 'Center',
          leaning_score: 0,
          bias_explanation: 'Neutral statistical coverage.',
          analysis_source: 'full_article',
          cached: false,
        }),
      });

    render(<App />);

    fireEvent.click(screen.getByRole('button', { name: 'Account menu' }));
    expect(screen.getByText('Add Google API Key')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Create account' }));
    fireEvent.change(screen.getByLabelText('Name'), {
      target: { value: 'Priya Nair' },
    });
    fireEvent.change(screen.getByLabelText('Email'), {
      target: { value: 'priya@example.com' },
    });
    fireEvent.change(screen.getByLabelText('Password'), {
      target: { value: 'password123' },
    });
    fireEvent.submit(
      screen.getByRole('button', { name: 'Create account', hidden: false })
    );

    await waitFor(() => {
      expect(window.localStorage.getItem('news_unbiased_token')).toBe(
        'jwt-token-123'
      );
    });

    fireEvent.click(screen.getByRole('button', { name: 'Account menu' }));
    expect(screen.getByText('Priya Nair')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Add Google API Key' }));
    fireEvent.change(screen.getByLabelText('Google API Key'), {
      target: { value: 'AIzaSyTest9876' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Save key' }));

    await waitFor(() => {
      expect(screen.getByText('Google API Key (••••9876)')).toBeInTheDocument();
    });

    expect(fetchSpy).toHaveBeenNthCalledWith(
      2,
      '/auth/api-key',
      expect.objectContaining({
        method: 'PUT',
        headers: expect.objectContaining({
          Authorization: 'Bearer jwt-token-123',
        }),
      })
    );

    fireEvent.click(screen.getByRole('button', { name: 'India' }));

    await waitFor(() => {
      expect(screen.getByText('Clean Energy Milestone')).toBeInTheDocument();
    });

    fireEvent.click(
      screen.getByRole('button', { name: /Clean Energy Milestone/i })
    );

    await waitFor(() => {
      expect(
        screen.getByText('Solar generation grew significantly this quarter.')
      ).toBeInTheDocument();
    });

    expect(fetchSpy).toHaveBeenNthCalledWith(
      4,
      '/articles/88/analyze',
      expect.objectContaining({
        method: 'POST',
        headers: expect.objectContaining({
          Authorization: 'Bearer jwt-token-123',
        }),
      })
    );

    fireEvent.mouseDown(document.body);
    fireEvent.click(screen.getByRole('button', { name: 'Account menu' }));
    fireEvent.click(screen.getByRole('button', { name: 'Log out' }));
    expect(window.localStorage.getItem('news_unbiased_token')).toBeNull();
  });

  test('restores authenticated user from stored JWT token on mount', async () => {
    window.localStorage.setItem('news_unbiased_token', 'stored-jwt-456');

    const fetchSpy = jest.spyOn(global, 'fetch').mockResolvedValueOnce({
      ok: true,
      json: async () => ({
        id: 9,
        name: 'Kabir',
        email: 'kabir@example.com',
        has_google_api_key: true,
        google_api_key_hint: '••••4321',
      }),
    });

    render(<App />);

    await waitFor(() => {
      expect(fetchSpy).toHaveBeenCalledWith(
        '/auth/me',
        expect.objectContaining({
          method: 'GET',
          headers: expect.objectContaining({
            Authorization: 'Bearer stored-jwt-456',
          }),
        })
      );
    });

    fireEvent.click(screen.getByRole('button', { name: 'Account menu' }));
    expect(screen.getByText('Kabir')).toBeInTheDocument();
    expect(screen.getByText('Google API Key (••••4321)')).toBeInTheDocument();
  });

  test('blocks AI analysis generation when logged out or missing account Google API key', async () => {
    const fetchSpy = jest.spyOn(global, 'fetch').mockResolvedValueOnce({
      ok: true,
      json: async () => ({
        query: 'India',
        new_articles_saved: 1,
        total_articles: 1,
        skip: 0,
        limit: 15,
        articles: [
          {
            id: 91,
            title: 'Energy Summit Begins',
            link: 'https://example.com/91',
            published: '2026-12-16T08:00:00Z',
            content: 'Delegates gathered today.',
            img_url: null,
          },
        ],
      }),
    });

    render(<App />);

    fireEvent.click(screen.getByRole('button', { name: 'India' }));
    await waitFor(() => {
      expect(screen.getByText('Energy Summit Begins')).toBeInTheDocument();
    });

    fireEvent.click(
      screen.getByRole('button', { name: /Energy Summit Begins/i })
    );

    expect(screen.getByRole('alert')).toHaveTextContent(
      /add your google api key/i
    );
    expect(
      screen.getByRole('button', { name: 'Add Google API Key' })
    ).toBeInTheDocument();
    expect(fetchSpy).toHaveBeenCalledTimes(1);
  });

  test('blocks unsafe credential URLs and clears session on 401 expiration', async () => {
    window.localStorage.setItem('news_unbiased_token', 'expiring-jwt');

    jest
      .spyOn(global, 'fetch')
      .mockResolvedValueOnce({
        ok: true,
        json: async () => ({
          id: 12,
          name: 'Sam',
          email: 'sam@example.com',
          has_google_api_key: true,
          google_api_key_hint: '••••0000',
        }),
      })
      .mockResolvedValueOnce({
        ok: true,
        json: async () => ({
          query: 'India',
          new_articles_saved: 1,
          total_articles: 1,
          skip: 0,
          limit: 15,
          articles: [
            {
              id: 95,
              title: 'Suspicious Link Story',
              link: 'https://user:pass@evil.example.com/phish',
              published: '2026-12-16T08:00:00Z',
              content: '<img src="javascript:alert(1)" />',
              img_url: 'https://user:pass@evil.example.com/img.png',
            },
          ],
        }),
      })
      .mockResolvedValueOnce({
        ok: false,
        status: 401,
        json: async () => ({ detail: 'Token has expired.' }),
      });

    render(<App />);

    await waitFor(() => {
      expect(screen.getByRole('button', { name: 'Account menu' })).toHaveClass(
        'is-signed-in'
      );
    });

    fireEvent.click(screen.getByRole('button', { name: 'India' }));
    await waitFor(() => {
      expect(screen.getByText('Suspicious Link Story')).toBeInTheDocument();
    });

    expect(
      screen.queryByRole('img', { name: 'Suspicious Link Story' })
    ).not.toBeInTheDocument();

    fireEvent.click(
      screen.getByRole('button', { name: /Suspicious Link Story/i })
    );

    await waitFor(() => {
      expect(window.localStorage.getItem('news_unbiased_token')).toBeNull();
    });
    expect(screen.queryByRole('link', { name: /visit article/i })).not.toBeInTheDocument();
  });

  test('polls beyond 5s for slow backfill and resets transient image failure on fresh search', async () => {
    jest.useFakeTimers();

    const fetchSpy = jest
      .spyOn(global, 'fetch')
      .mockResolvedValueOnce({
        ok: true,
        json: async () => ({
          query: 'Climate',
          new_articles_saved: 1,
          total_articles: 1,
          skip: 0,
          limit: 15,
          articles: [
            {
              id: 78,
              title: 'Solar Microgrid Expansion',
              link: 'https://example.com/78',
              published: '2026-12-16T08:00:00Z',
              content: 'Summary',
              img_url: null,
            },
          ],
        }),
      })
      .mockResolvedValueOnce({
        ok: true,
        json: async () => ({ images: {} }),
      })
      .mockResolvedValueOnce({
        ok: true,
        json: async () => ({ images: {} }),
      })
      .mockResolvedValueOnce({
        ok: true,
        json: async () => ({
          images: { 78: 'https://cdn.example.com/78.jpg' },
        }),
      })
      .mockResolvedValueOnce({
        ok: true,
        json: async () => ({
          query: 'Climate',
          new_articles_saved: 0,
          total_articles: 1,
          skip: 0,
          limit: 15,
          articles: [
            {
              id: 78,
              title: 'Solar Microgrid Expansion',
              link: 'https://example.com/78',
              published: '2026-12-16T08:00:00Z',
              content: 'Summary',
              img_url: 'https://cdn.example.com/78.jpg',
            },
          ],
        }),
      });

    render(<App />);

    fireEvent.click(screen.getByRole('button', { name: 'Climate' }));
    await waitFor(() => {
      expect(screen.getByText('Solar Microgrid Expansion')).toBeInTheDocument();
    });

    jest.advanceTimersByTime(4600);
    await waitFor(() => {
      expect(fetchSpy).toHaveBeenCalledTimes(3);
    });
    expect(
      screen.queryByRole('img', { name: 'Solar Microgrid Expansion' })
    ).not.toBeInTheDocument();

    jest.advanceTimersByTime(3000);
    await waitFor(() => {
      expect(
        screen.getByRole('img', { name: 'Solar Microgrid Expansion' })
      ).toHaveAttribute('src', 'https://cdn.example.com/78.jpg');
    });

    // Simulate a transient browser image load failure on the card
    fireEvent.error(
      screen.getByRole('img', { name: 'Solar Microgrid Expansion' })
    );
    expect(
      screen.queryByRole('img', { name: 'Solar Microgrid Expansion' })
    ).not.toBeInTheDocument();

    // Fresh search for the same article should clear imgFailed and retry rendering
    fireEvent.click(screen.getByRole('button', { name: 'Climate' }));
    await waitFor(() => {
      expect(
        screen.getByRole('img', { name: 'Solar Microgrid Expansion' })
      ).toHaveAttribute('src', 'https://cdn.example.com/78.jpg');
    });

    jest.useRealTimers();
  });

  test('renders already-cached complete images immediately without staying hidden', async () => {
    const completeDescriptor = Object.getOwnPropertyDescriptor(
      HTMLImageElement.prototype,
      'complete'
    );
    const widthDescriptor = Object.getOwnPropertyDescriptor(
      HTMLImageElement.prototype,
      'naturalWidth'
    );

    Object.defineProperty(HTMLImageElement.prototype, 'complete', {
      configurable: true,
      get: () => true,
    });
    Object.defineProperty(HTMLImageElement.prototype, 'naturalWidth', {
      configurable: true,
      get: () => 320,
    });

    try {
      jest.spyOn(global, 'fetch').mockResolvedValueOnce({
        ok: true,
        json: async () => ({
          query: 'India',
          new_articles_saved: 0,
          total_articles: 1,
          skip: 0,
          limit: 15,
          articles: [
            {
              id: 81,
              title: 'Cached Photo Headline',
              link: 'https://example.com/81',
              published: '2026-12-16T08:00:00Z',
              content: 'Summary',
              img_url: 'https://cdn.example.com/81.jpg',
            },
          ],
        }),
      });

      render(<App />);
      fireEvent.click(screen.getByRole('button', { name: 'India' }));

      await waitFor(() => {
        const img = screen.getByRole('img', { name: 'Cached Photo Headline' });
        expect(img).toHaveClass('is-loaded');
        expect(img).toHaveAttribute('loading', 'eager');
      });
    } finally {
      if (completeDescriptor) {
        Object.defineProperty(
          HTMLImageElement.prototype,
          'complete',
          completeDescriptor
        );
      } else {
        delete HTMLImageElement.prototype.complete;
      }
      if (widthDescriptor) {
        Object.defineProperty(
          HTMLImageElement.prototype,
          'naturalWidth',
          widthDescriptor
        );
      } else {
        delete HTMLImageElement.prototype.naturalWidth;
      }
    }
  });
});
