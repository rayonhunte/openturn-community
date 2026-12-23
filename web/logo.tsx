// The OpenTurn mark: a friendly robot on the brand green. web/landing.html and the
// favicons in web/index.html and web/landing.html carry the same drawing.
export function BrandMark({size=32}:{size?:number}){
 return <svg className="brand-mark" width={size} height={size} viewBox="0 0 64 64" aria-hidden="true" focusable="false">
  <rect width="64" height="64" rx="16" fill="#174d40"/>
  <path d="M32 22v-7.5" stroke="#d4e4ab" strokeWidth="3"/><circle cx="32" cy="13" r="4.2" fill="#d4e4ab"/>
  <rect x="13" y="22" width="38" height="29" rx="10" fill="#fff"/>
  <rect x="9" y="31" width="4" height="10" rx="2" fill="#fff"/><rect x="51" y="31" width="4" height="10" rx="2" fill="#fff"/>
  <circle cx="24.5" cy="35" r="4" fill="#174d40"/><circle cx="39.5" cy="35" r="4" fill="#174d40"/>
  <path d="M26 43q6 3.5 12 0" fill="none" stroke="#174d40" strokeWidth="2.4" strokeLinecap="round"/>
 </svg>;
}
