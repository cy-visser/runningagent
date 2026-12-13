/** Recharts font size in rem so SVG text scales with the root font size. */
export const rem = (px: number): string => `${px / 16}rem`;

/** Shared Recharts tooltip box styling. */
export const chartTooltipStyle = (fontPx = 14) => ({
  borderRadius: 12,
  border: "1px solid #E2E8F0",
  boxShadow: "0 8px 20px rgba(15,23,42,0.08)",
  fontSize: rem(fontPx),
});
