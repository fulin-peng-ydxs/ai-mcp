// Copy into extension/adapters/ and replace the example API with the actual system's contract.
// The reserved .invalid domain intentionally never points to a production site.
import {check,integer,tool} from '../framework.mjs';

export default {
  base:'https://tickets.example.invalid/api/',
  tools:{
    get_ticket:tool('按工单 ID 查询当前账号负责的工单。',{id:integer()},['id'])
  },
  async identify(get) {
    const me = await get('me');
    check(typeof me?.login === 'string' && me.login.trim(), 'login_required');
    return me.login;
  },
  async execute({tool,args,account,get}) {
    check(tool === 'get_ticket', 'bad_request');
    const ticket = await get('tickets/' + args.id);
    check(ticket?.id === args.id && ticket.assignee === account,'out_of_scope');
    check(typeof ticket.title === 'string' && typeof ticket.status === 'string');
    return {id:ticket.id,title:ticket.title,status:ticket.status};
  }
};
