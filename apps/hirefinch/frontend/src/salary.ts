// Pay as it was published ("$120k–150k a year", "₹30–40 LPA"), and LPA amounts shown in another currency.
// The same wording as the server's salary_label (backend jobs/parser.py).

export type SalaryPeriod = "year" | "month" | "day" | "hour";

export interface PublishedPay {
  salary_text: string | null;
  salary_min?: number | null;
  salary_max?: number | null;
  salary_currency?: string | null;
  salary_period?: SalaryPeriod | null;
}

const SIGNS: Record<string, string> = { USD: "$", EUR: "€", GBP: "£", INR: "₹" };
const PER: Record<SalaryPeriod, string> = { year: "a year", month: "a month", day: "a day", hour: "an hour" };

const trim = (n: number, digits = 2) => String(Number(n.toFixed(digits)));

function short(value: number): string {
  if (value >= 1_000_000 && value % 10_000 === 0) return `${trim(value / 1_000_000)}M`;
  if (value >= 10_000 && value % 100 === 0) return `${trim(value / 1000)}k`;
  return value.toLocaleString("en-US", { maximumFractionDigits: 2 });
}

export function salaryLabel(min: number | null, max: number | null, currency: string, period: SalaryPeriod | null): string {
  const sign = SIGNS[currency] ?? `${currency} `;
  const lpa = currency === "INR" && (period === null || period === "year");
  const fmt = lpa ? (v: number) => trim(v / 100000) : short;
  let amount: string;
  if (min !== null && max !== null && min !== max) amount = `${sign}${fmt(min)}–${fmt(max)}`;
  else if (min === null && max !== null) amount = `up to ${sign}${fmt(max)}`;
  else if (min !== null && max === null) amount = `from ${sign}${fmt(min)}`;
  else amount = `${sign}${fmt(min ?? max ?? 0)}`;
  if (lpa) return `${amount} LPA`;
  return period ? `${amount} ${PER[period]}` : amount;
}

/** A job's pay as written; the stored text for jobs saved before the currency was kept. */
export function formatSalary(job: PublishedPay): string | null {
  const min = job.salary_min ?? null;
  const max = job.salary_max ?? null;
  if (job.salary_currency && (min !== null || max !== null)) return salaryLabel(min, max, job.salary_currency, job.salary_period ?? null);
  return job.salary_text;
}

// The countries offered in Profile → Common questions, and a few more, with their currency.
const COUNTRY_CURRENCY: Record<string, string> = {
  "united states": "USD", usa: "USD", us: "USD", "united states of america": "USD",
  "united kingdom": "GBP", uk: "GBP", "great britain": "GBP", england: "GBP", scotland: "GBP", wales: "GBP",
  singapore: "SGD", "united arab emirates": "AED", uae: "AED", canada: "CAD", australia: "AUD", "new zealand": "NZD",
  switzerland: "CHF", japan: "JPY", sweden: "SEK", norway: "NOK", denmark: "DKK", poland: "PLN",
  germany: "EUR", france: "EUR", netherlands: "EUR", ireland: "EUR", spain: "EUR", italy: "EUR", portugal: "EUR",
  belgium: "EUR", austria: "EUR", finland: "EUR", greece: "EUR", luxembourg: "EUR", estonia: "EUR", croatia: "EUR",
  india: "INR",
};

/**
 * The currency to show LPA amounts in: the one of your country of residence when you have set an
 * exchange rate for it, otherwise your only exchange rate. Null when neither applies (or it is INR).
 */
export function preferredCurrency(country: string | null | undefined, fxRatesToInr: Record<string, number>): string | null {
  const fromCountry = country ? COUNTRY_CURRENCY[country.trim().toLowerCase()] : undefined;
  if (fromCountry && fromCountry !== "INR" && fxRatesToInr[fromCountry] > 0) return fromCountry;
  const rated = Object.keys(fxRatesToInr).filter((code) => fxRatesToInr[code] > 0);
  return rated.length === 1 ? rated[0] : null;
}

/** "About $36k a year (USD = ₹84)": an LPA amount in your preferred currency, or null. */
export function lpaInPreferredCurrency(lpa: number | null, country: string | null | undefined, fxRatesToInr: Record<string, number>): string | null {
  const currency = preferredCurrency(country, fxRatesToInr);
  if (lpa === null || lpa <= 0 || currency === null) return null;
  const rate = fxRatesToInr[currency];
  const yearly = (lpa * 100000) / rate;
  const rounded = yearly >= 10_000 ? Math.round(yearly / 100) * 100 : Math.round(yearly);
  return `About ${salaryLabel(rounded, rounded, currency, "year")} (${currency} = ₹${rate})`;
}
