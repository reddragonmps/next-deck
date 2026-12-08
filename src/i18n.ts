import { en, type TranslationKey } from "./locales/en";
import { es } from "./locales/es";

type Variables = Record<string, string | number>;

const localeStrings = {
  en,
  es,
} as const satisfies Record<string, Record<TranslationKey, string>>;

export type Locale = keyof typeof localeStrings;

const availableLocales = Object.keys(localeStrings) as Locale[];

const systemLanguage =
  (document.documentElement.lang || navigator.language || "en").toLowerCase();

const currentLocale =
  availableLocales.find((locale) => systemLanguage.startsWith(locale)) ?? "en";

function interpolate(text: string, variables?: Variables): string {
  if (!variables) return text;
  return Object.entries(variables).reduce(
    (result, [key, value]) => result.split(`{${key}}`).join(String(value)),
    text,
  );
}

export function t(key: TranslationKey, variables?: Variables): string {
  return interpolate(localeStrings[currentLocale][key], variables);
}
