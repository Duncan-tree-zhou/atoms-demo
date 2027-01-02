import { STARTER_TEMPLATES } from './starter-templates';

describe('Starter site templates catalog', () => {
  test('Should provide 4–6 curated templates with unique ids and structured prompts', () => {
    expect(STARTER_TEMPLATES.length).toBeGreaterThanOrEqual(4);
    expect(STARTER_TEMPLATES.length).toBeLessThanOrEqual(6);

    const ids = new Set<string>();
    for (const template of STARTER_TEMPLATES) {
      expect(template.id.trim()).not.toBe('');
      expect(ids.has(template.id)).toBe(false);
      ids.add(template.id);

      expect(template.category.trim()).not.toBe('');
      expect(template.title.trim()).not.toBe('');
      expect(template.summary.trim()).not.toBe('');
      expect(template.prompt.trim().length).toBeGreaterThanOrEqual(80);
    }
  });
});
