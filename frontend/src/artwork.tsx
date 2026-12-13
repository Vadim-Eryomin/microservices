// The same microphone and abstract stage motifs are used across the site.
export function Microphone() {
  const spokes = Array.from({ length: 32 }, (_, i) => {
    const angle = (i * Math.PI) / 16,
      r = i % 2 ? 132 : 174;
    return [257 + Math.cos(angle) * r, 211 + Math.sin(angle) * r].join(',');
  });
  return (
    <svg className="mic" viewBox="0 0 530 406" fill="none" aria-hidden="true">
      <defs>
        <linearGradient id="metal" x1="0" x2="1" y1="0.5" y2="0.5">
          <stop stopColor="#382397" />
          <stop offset=".18" stopColor="#754ffd" />
          <stop offset=".36" stopColor="#a693ff" />
          <stop offset=".48" stopColor="#8c71f7" />
          <stop offset=".8" stopColor="#5a35de" />
          <stop offset="1" stopColor="#352088" />
        </linearGradient>
        <linearGradient id="shell" x1="0" x2=".95" y1=".15" y2=".6">
          <stop stopColor="#ffffff" />
          <stop offset=".48" stopColor="#f8f6ff" />
          <stop offset=".78" stopColor="#d7ccff" />
          <stop offset="1" stopColor="#a592f8" />
        </linearGradient>
        <linearGradient id="coral" x1=".2" y1=".2" x2=".9" y2=".8">
          <stop stopColor="#ffa48d" />
          <stop offset="1" stopColor="#ff715c" />
        </linearGradient>
        <pattern id="dots" width="5" height="5" patternUnits="userSpaceOnUse">
          <circle cx="2" cy="2" r="1.25" fill="#180b3e" opacity=".8" />
        </pattern>
        <path id="spark" d="M0 -27 Q2 -3 24 0 Q2 3 0 27 Q-3 3 -24 0 Q-3 -3 0 -27Z" />
        <path
          id="cable"
          d="M200 301C151 370 267 411 359 356C437 309 419 259 375 280C318 308 420 445 581 330"
        />
      </defs>
      <polygon points={spokes.join(' ')} fill="url(#coral)" transform="rotate(-8,257,211)" />
      <use href="#cable" stroke="#291d55" strokeWidth="13" strokeLinecap="round" />
      <use href="#cable" stroke="#64509d" strokeWidth="3" transform="translate(0,-2)" />
      <g transform="translate(264 194) rotate(32)" stroke="#25174c" strokeWidth="5.6" strokeLinejoin="round">
        <path d="M-23 89L-16 132Q0 141 16 132L23 89Z" fill="#423576" />
        <path d="M-17 112Q0 119 17 112M-16 124Q0 130 16 124" strokeWidth="4" />
        <path d="M-69 -20L-35 99Q0 114 35 99L69 -20Z" fill="url(#metal)" />
        <path d="M-34 90Q0 103 34 90" strokeWidth="4" />
        <path d="M-38 17L-23 78" stroke="#c6b8ff" strokeWidth="5" strokeLinecap="round" />
        <path d="M-20 27Q0 34 20 27L13 69Q0 76 -13 69Z" fill="#2b1d52" strokeWidth="4" />
        <circle cy="47" r="9" strokeWidth="3.5" fill="#ff977f" />
        <rect x="-89" y="-146" width="178" height="161" rx="76" fill="url(#shell)" />
        <path d="M-85 -75Q0 -30 85 -75V-48Q0 -4 -85 -48Z" fill="#9985fb" strokeWidth="4" />
        {[-1, 1].map((side) => (
          <g key={side} transform={'scale(' + side + ',1)'}>
            {[0, 1, 2].map((n) => (
              <g key={n}>
                <path
                  d={
                    'M17 ' +
                    (-115 + n * 20) +
                    ' Q41 ' +
                    (-117 + n * 20) +
                    ' ' +
                    (39 + 13 * n) +
                    ' ' +
                    (-120 + n * 17)
                  }
                  strokeWidth="12"
                  strokeLinecap="round"
                />
                <path
                  d={
                    'M17 ' +
                    (-115 + n * 20) +
                    ' Q41 ' +
                    (-117 + n * 20) +
                    ' ' +
                    (39 + 13 * n) +
                    ' ' +
                    (-120 + n * 17)
                  }
                  strokeWidth="5"
                  stroke="#4c3b75"
                  strokeLinecap="round"
                />
              </g>
            ))}
            <path d="M16 -18 Q41 -20 65 -29" strokeLinecap="round" strokeWidth="10" />
          </g>
        ))}
        <path d="M-88 -77Q0 -35 88 -77Q98 -71 91 -57Q0 -13 -91 -57Q-98 -71 -88 -77Z" fill="url(#metal)" />
        <path d="M-79 -68Q-46 -54 -20 -53" stroke="#d9cdff" strokeWidth="4" strokeLinecap="round" />
        <path
          d="M-6 -144Q52 -143 79 -103L59 -106Q37 -127 -6 -144Z"
          fill="url(#dots)"
          opacity=".55"
          stroke="none"
        />
        <path d="M-69 -95Q-58 -118 -35 -125" stroke="#fff" strokeWidth="9" strokeLinecap="round" />
      </g>
      <g stroke="#281458" strokeWidth="7" strokeLinecap="round">
        <path d="M397 59L414 32M417 81L461 64M426 109L455 111" />
      </g>
      <g fill="#603be1">
        <use href="#spark" transform="translate(132 77) scale(1.05)" />
        <use href="#spark" transform="translate(465 225) scale(1.28)" />
        <use href="#spark" transform="translate(433 254) scale(.5)" />
      </g>
      <use href="#spark" transform="translate(102 326) scale(.75)" fill="#281458" />
      <path
        d="M16 210l16 -30 15 34 15 -30 14 32 16 -31"
        stroke="#714bff"
        strokeWidth="8"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
      <circle cx="192" cy="36" r="6" fill="#fff" />
      <circle cx="63" cy="270" r="7" fill="#ff7a66" />
    </svg>
  );
}

export function Motif({ index }: { index: number }) {
  const variant = index % 4;
  return (
    <svg className={'motif motif-' + variant} viewBox="0 0 88 88" aria-hidden="true">
      {variant === 0 && (
        <g fill="none" stroke="currentColor" strokeWidth="4.3" transform="rotate(-35 44 44)">
          {Array.from({ length: 6 }, (_, i) => (
            <ellipse key={i} cx={14 + i * 12} cy="44" rx="14" ry="38" />
          ))}
        </g>
      )}
      {variant === 1 && (
        <g fill="none" stroke="currentColor" strokeWidth="4.8">
          {Array.from({ length: 6 }, (_, i) => (
            <rect
              key={i}
              x="16"
              y="16"
              width="56"
              height="56"
              rx="7"
              transform={'rotate(' + i * 15 + ' 44 44)'}
            />
          ))}
        </g>
      )}
      {variant === 2 && (
        <g fill="currentColor">
          {Array.from({ length: 9 }, (_, i) => (
            <ellipse key={i} cx="44" cy="44" rx="7" ry="42" transform={'rotate(' + 20 * i + ' 44 44)'} />
          ))}
        </g>
      )}
      {variant === 3 && (
        <g fill="none" stroke="currentColor" strokeWidth="6">
          {Array.from({ length: 7 }, (_, i) => (
            <path key={i} d="M-9 10Q12 -8 37 10T97 10" transform={'translate(0,' + i * 12 + ')'} />
          ))}
        </g>
      )}
    </svg>
  );
}
