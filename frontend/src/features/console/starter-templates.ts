export interface StarterTemplate {
  readonly id: string;
  readonly category: string;
  readonly title: string;
  readonly summary: string;
  readonly prompt: string;
}

export const STARTER_TEMPLATES: readonly StarterTemplate[] = Object.freeze([
  Object.freeze({
    id: 'coffee-roastery',
    category: 'Hospitality',
    title: 'Artisan Coffee Roastery',
    summary: 'Hero · Seasonal menu · Table reservation form',
    prompt:
      'Build a warm, editorial landing page for an artisan coffee roastery and tasting room called Ember & Grain. Include a clean hero section with opening hours, a filterable seasonal espresso and pour-over menu with tasting notes and prices, a roastery story band, and an interactive table reservation form (name, email, date, time, party size, and notes) that submits to site data with clear confirmation feedback. Use light neutral surfaces, crisp typography, and a responsive layout for desktop and mobile.',
  }),
  Object.freeze({
    id: 'event-rsvp',
    category: 'Event',
    title: 'Event Registration & Speakers',
    summary: 'Schedule · Speaker lineup · RSVP form',
    prompt:
      'Build a crisp, modern event landing page for a one-day design and web engineering summit called Northstar Craft 2027. Include a hero with date, venue, and primary RSVP CTA, a speaker lineup grid with short bios, a tabbed schedule timeline (Morning, Afternoon, Workshops), a concise FAQ, and an interactive RSVP registration form (full name, email, track preference, and notes) that saves submissions to site data with instant confirmation.',
  }),
  Object.freeze({
    id: 'designer-portfolio',
    category: 'Portfolio',
    title: 'Independent Designer Portfolio',
    summary: 'Case studies · About · Project inquiry form',
    prompt:
      'Build a refined, minimalist portfolio website for an independent product designer and frontend engineer. Include a concise hero introduction with availability status, 4 featured case study cards with measurable outcomes and expandable detail modals, a capabilities and process overview, and an interactive project inquiry form (name, email, project scope, timeline, and brief) that submits to site data.',
  }),
  Object.freeze({
    id: 'product-waitlist',
    category: 'Launch',
    title: 'Product Launch Waitlist',
    summary: 'Feature highlights · FAQ · Early-access signup',
    prompt:
      'Build a clean, high-trust product launch waitlist page for a calm collaborative notes app called Fieldbook. Include a focused hero with an interactive workflow preview, 3–4 concrete feature highlight cards, an expandable FAQ accordion, and an early-access waitlist form (email, role, and optional team size) that submits to site data and shows a clear confirmation state.',
  }),
  Object.freeze({
    id: 'studio-booking',
    category: 'Services',
    title: 'Local Studio & Consulting',
    summary: 'Services · Pricing tiers · Consultation booking',
    prompt:
      'Build a calm, trustworthy website for a boutique architecture and interior studio called Studio Alder. Include a hero positioning statement, a structured services section with transparent pricing tiers, selected client testimonials, and an interactive consultation request form (name, email, service type, preferred timeframe, and project details) that submits to site data.',
  }),
  Object.freeze({
    id: 'interactive-showcase',
    category: 'Interactive',
    title: 'Interactive Mini-Game & Showcase',
    summary: 'Playable canvas · Scoreboard · Instant replay',
    prompt:
      'Build a crisp, playful minimalist browser mini-game and showcase called Chroma Pulse — a fast pattern-memory and reaction grid game. Include keyboard and pointer controls, selectable difficulty levels, live score and best-streak tracking, a concise how-to-play drawer, and instant zero-friction replay, styled with a clean light minimalist aesthetic.',
  }),
]);
