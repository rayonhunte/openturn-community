import type {BusinessCalendar} from './business-calendar';
export type Status='waiting'|'booked'|'called'|'serving'|'completed'|'cancelled';
export type Ticket={id:string;number:string;serviceId:string;kind:'walkin'|'appointment';status:Status;createdAt:number;scheduledAt?:number;laneId?:string;arrivedAt?:number;startedAt?:number;calledAt?:number;completedAt?:number;duration:number;version:number;source:'customer'|'desk'};
export type State={version:number;session:string;expiresAt:number|null;expired:boolean;clockAt:number;clockBase:number;calendar?:BusinessCalendar;services:{id:string;name:string;duration:number;description:string;enabled:boolean}[];lanes:{id:string;name:string;staffed:boolean}[];limits?:{services:number;bays:number};open:number;close:number;tickets:Ticket[];events:{id:string;at:number;ticket:string;type:string;message:string;delivery:'simulated'}[];sequence:number;receipts:Record<string,unknown>};
export type Command={type:string;[key:string]:unknown};
