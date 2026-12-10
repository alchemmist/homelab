/* One long-lived libc resolver context, confined to the loopback DNS fixture. */
#include <arpa/inet.h>
#include <arpa/nameser.h>
#include <resolv.h>
#include <stdio.h>
#include <string.h>

int main(int argc, char **argv) {
    if (argc != 2 || (strcmp(argv[1], "ordinary") && strcmp(argv[1], "stayopen"))) return 2;
    struct __res_state st = {0};
    if (res_ninit(&st) != 0) return 3;
    st.nscount = 1;
    st.nsaddr_list[0] = (struct sockaddr_in){.sin_family=AF_INET, .sin_port=htons(25457), .sin_addr.s_addr=htonl(INADDR_LOOPBACK)};
    st.retrans = 1; st.retry = 2;
    st.options = RES_RECURSE | (strcmp(argv[1], "stayopen") ? 0 : RES_STAYOPEN);
    char line[8];
    while (fgets(line,sizeof(line),stdin)) {
        unsigned char buf[4096]; ns_msg msg; ns_rr rr; char addr[INET_ADDRSTRLEN];
        int n=res_nquery(&st,"api.socrat.alchemmist.xyz.",ns_c_in,ns_t_a,buf,sizeof(buf));
        if (n<0) puts("no-answer");
        else if(ns_initparse(buf,n,&msg)||ns_msg_count(msg,ns_s_an)!=1||ns_parserr(&msg,ns_s_an,0,&rr)||ns_rr_type(rr)!=ns_t_a||ns_rr_class(rr)!=ns_c_in||ns_rr_ttl(rr)!=0||ns_rr_rdlen(rr)!=4||!inet_ntop(AF_INET,ns_rr_rdata(rr),addr,sizeof(addr))) return 4;
        else puts(addr);
        fflush(stdout);
    }
    res_nclose(&st); return 0;
}
