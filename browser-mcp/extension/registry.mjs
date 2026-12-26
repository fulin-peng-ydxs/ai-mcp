import {createReader,define} from './framework.mjs';
import a_yuque from './adapters/yuque.mjs';

export const read = createReader([
  define('yuque', a_yuque)
]);
