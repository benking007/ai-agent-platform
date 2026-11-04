export default function MicroIcon({ name = 'app', size = 20 }) {
  return <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
    {name === 'trash' ? <><path d="M3 6h18M9 6V3h6v3M5 6l1 15h12l1-15M10 10v7M14 10v7" /></>
      : name === 'refresh' ? <><path d="M20 5v6h-6M4 19v-6h6" /><path d="M6.1 7a7 7 0 0 1 11.6-1L20 9M4 15l2.3 3A7 7 0 0 0 17.9 17" /></>
        : name === 'share' ? <><path d="M12 16V3m-4 4 4-4 4 4M5 13v7h14v-7" /></>
          : name === 'plus' ? <path d="M12 5v14M5 12h14" />
            : name === 'play' ? <path d="m9 5 10 7-10 7V5Z" />
              : <><rect x="3" y="3" width="18" height="18" rx="4" /><path d="M7 16v-3m5 3V8m5 8v-5" /></>}
  </svg>;
}
