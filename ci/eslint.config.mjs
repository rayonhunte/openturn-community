// Browser callbacks execute in DOM contexts; the harness executes under Node.
export default [{files:['tests/**/*.mjs'],languageOptions:{ecmaVersion:'latest',sourceType:'module',globals:Object.fromEntries([
 'process','console','fetch','URL','URLSearchParams','crypto','Buffer','Response','Request','Headers',
 'setTimeout','clearTimeout','setInterval','clearInterval','document','window','location','history',
 'performance','getComputedStyle','MutationObserver','innerWidth','innerHeight','HTMLElement','Element',
 'localStorage','sessionStorage','requestAnimationFrame',
].map(name=>[name,'readonly']))},rules:{'no-undef':'error'}}];
