import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import App from './App';

describe('News Unbiased search integration', () => {
  beforeEach(() => {
    jest.restoreAllMocks();
  });

  test('validates blank query without calling fetch', () => {
    const fetchSpy = jest.spyOn(global, 'fetch');
    render(<App />);

    expect(
      screen.getByText(/enter a topic above to search/i)
    ).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: /^search$/i }));

    expect(screen.getByRole('alert')).toHaveTextContent(/please enter a search query/i);
    expect(fetchSpy).not.toHaveBeenCalled();
  });

  test('searches backend, renders clickable grid cards, and opens AI summary & bias popup', async () => {
    let resolveFetch;
    const fetchPromise = new Promise((resolve) => {
      resolveFetch = resolve;
    });

    const fetchSpy = jest
      .spyOn(global, 'fetch')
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

    fireEvent.change(screen.getByLabelText(/search news topics/i), {
      target: { value: 'India' },
    });
    fireEvent.click(screen.getByRole('button', { name: /^search$/i }));

    expect(screen.getByRole('status')).toHaveTextContent(/fetching articles/i);
    expect(fetchSpy).toHaveBeenCalledWith(
      '/search?query=India&skip=0&limit=20',
      expect.objectContaining({ method: 'GET' })
    );

    resolveFetch({
      ok: true,
      json: async () => ({
        query: 'India',
        new_articles_saved: 2,
        total_articles: 2,
        skip: 0,
        limit: 20,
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

    // Click the first article card to open the AI summary & bias meter popup
    fireEvent.click(
      screen.getByRole('button', { name: /india economy expands - reuters/i })
    );

    const dialog = screen.getByRole('dialog');
    expect(dialog).toBeInTheDocument();

    await waitFor(() => {
      expect(
        screen.getByText('India posted stronger quarterly manufacturing growth.')
      ).toBeInTheDocument();
    });

    expect(fetchSpy).toHaveBeenNthCalledWith(
      2,
      '/articles/10/analyze',
      expect.objectContaining({ method: 'POST' })
    );
    expect(screen.getByText(/Center-Left \(-25\)/i)).toBeInTheDocument();
    expect(screen.getByText(/28% \(Low Bias\)/i)).toBeInTheDocument();
    expect(screen.getByText('Official statistics')).toBeInTheDocument();

    const visitButton = screen.getByRole('link', { name: /visit article/i });
    expect(visitButton).toHaveAttribute('href', 'https://news.google.com/rss/articles/10');
    expect(visitButton).toHaveAttribute('target', '_blank');

    fireEvent.click(screen.getByRole('button', { name: /close popup/i }));
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  });

  test('paginates with skip and limit parameters', async () => {
    const fetchSpy = jest
      .spyOn(global, 'fetch')
      .mockResolvedValueOnce({
        ok: true,
        json: async () => ({
          query: 'India',
          new_articles_saved: 1,
          total_articles: 25,
          skip: 0,
          limit: 20,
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
          skip: 20,
          limit: 20,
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
      '/search?query=India&skip=20&limit=20',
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
          limit: 20,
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
});
