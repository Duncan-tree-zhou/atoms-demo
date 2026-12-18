const highlights = [
  {
    title: 'React + Vite',
    body: 'JSX components with instant dev reload and a production build.',
  },
  {
    title: 'Subpath safe',
    body: 'Relative asset paths keep the site working under /p/<session-id>/.',
  },
  {
    title: 'Ready to shape',
    body: 'Replace this empty state in src/App.jsx and make it your own.',
  },
]

export default function App() {
  return (
    <main className="page">
      <section className="card" aria-labelledby="starter-title">
        <span className="badge">
          <svg
            className="badge-mark"
            viewBox="0 0 24 24"
            width="16"
            height="16"
            fill="none"
            stroke="currentColor"
            strokeWidth="1.8"
            strokeLinecap="round"
            strokeLinejoin="round"
            aria-hidden="true"
          >
            <path d="M12 3 4 7.5v9L12 21l8-4.5v-9L12 3Z" />
            <path d="M12 12 4 7.5M12 12l8-4.5M12 12v9" />
          </svg>
          Starter template
        </span>

        <h1 id="starter-title">Your site is ready.</h1>
        <p className="lead">
          A clean starting point built with Vite and React. Edit{' '}
          <code>src/App.jsx</code> to build your page.
        </p>

        <ul className="highlights">
          {highlights.map((item) => (
            <li key={item.title} className="highlight">
              <h2>{item.title}</h2>
              <p>{item.body}</p>
            </li>
          ))}
        </ul>

        <footer className="footer">
          <span>Vite + React</span>
          <span aria-hidden="true">·</span>
          <span>Static client-side site</span>
        </footer>
      </section>
    </main>
  )
}
