/** `"1.24"` -> `1,24 $`, `"10.00"` -> `10 $`; the backend sends USD as text. */
export function formatUsd(amount: string): string {
  const value = Number(amount);
  const digits = Number.isInteger(value) ? 0 : 2;
  return `${value.toLocaleString("tr-TR", {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  })} $`;
}

/** `"2027-01-01"` -> `1 Ocak`: a calendar day, the same in every time zone. */
export function formatDay(isoDate: string): string {
  return new Intl.DateTimeFormat("tr-TR", { day: "numeric", month: "long", timeZone: "UTC" }).format(
    new Date(`${isoDate}T00:00:00Z`),
  );
}
