import path from 'node:path';
import {existsSync,readFileSync,statSync} from 'node:fs';
import {fileURLToPath} from 'node:url';

const runtimeRoot=fileURLToPath(new URL('../',import.meta.url));

export function defaultFontsDir(runtime=runtimeRoot){
  const skill=path.resolve(runtime,'../..'),project=path.resolve(skill,'../..');
  if(path.basename(path.dirname(skill))!=='skills'||!existsSync(path.join(project,'package.json')))
    return path.join(skill,'fonts');
  // Git 工作树共享主项目字体库；普通克隆或源码包使用自己的项目根目录。
  const gitFile=path.join(project,'.git');
  if(existsSync(gitFile)&&statSync(gitFile).isFile()){
    const gitDir=path.resolve(project,readFileSync(gitFile,'utf8').trim().replace(/^gitdir:\s*/,''));
    const commonFile=path.join(gitDir,'commondir');
    if(existsSync(commonFile)){
      const common=path.resolve(gitDir,readFileSync(commonFile,'utf8').trim());
      if(path.basename(common)==='.git')return path.join(path.dirname(common),'fonts');
    }
  }
  return path.join(project,'fonts');
}

export function resolveFontsDir(value,environment=process.env){
  return path.resolve(value??environment.FONTS_DIR??defaultFontsDir());
}
