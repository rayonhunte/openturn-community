import {chromium} from 'playwright';
export function launchOptions(platform=process.platform,chromePath=process.env.CHROME_PATH){
 const executablePath=chromePath||(platform==='win32'?'C:/Program Files/Google/Chrome/Application/chrome.exe':undefined);
 return {headless:true,...(executablePath?{executablePath}:{})};
}
export function launchBrowser(){return chromium.launch(launchOptions());}
