'use strict';
class SocratBotPublisher {
 constructor(){
  this.name='socratBotPublisher';
  this.displayName='Socrat Alerts Publisher';
  this.properties=[{displayName:'Publisher Token',name:'token',type:'string',typeOptions:{password:true},default:''}];
 }
}
module.exports={SocratBotPublisher};
