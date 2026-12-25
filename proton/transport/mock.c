/* Separate fake C symbol for --mock builds. No curl or network code here. */
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <stdlib.h>
#include <sys/stat.h>
#define vm_proton_finish finish_mock
#include "response.h"
#undef vm_proton_finish
uint64_t vm_proton_finish(uint8_t *out,size_t n,uint64_t *state,size_t count) {
    (void)state; (void)count; return finish_mock(out,n);
}
void vm_proton_drop(uint64_t *state,size_t count) { (void)state; (void)count; finish_mock(NULL,0); }

#define EQ(p, n, literal) ((n) == sizeof(literal)-1 && !memcmp(p, literal, n))
static int contains(const uint8_t *p, size_t n, const char *value) {
    size_t m = strlen(value);
    if (m > n) return 0;
    for (size_t i = 0; i <= n - m; ++i)
        if (!memcmp(p+i, value, m)) return 1;
    return 0;
}

extern uint64_t vm_fixture_enroll(int step, const uint8_t *body, size_t length, uint8_t *out, size_t capacity);

uint64_t vm_proton_https(const uint8_t *uid, size_t uid_len,
                         const uint8_t *token, size_t token_len,
                         const uint8_t *route, size_t len, const uint8_t *body, size_t body_len,
                         const uint8_t *hv, size_t hv_len, uint8_t *out, size_t capacity, uint64_t *meta, size_t slots, uint64_t *state,size_t count) {
    (void)state; (void)count;
    finish_mock(NULL,0);
    if (slots != 2 || (hv_len && !EQ(hv,hv_len,"synthetic-verification"))) return 0;
    const char *file = NULL;
    const char *dir = getenv("VULTIMAIL_MOCK_DIR");
    if (!dir || !*dir || !capacity) return 0;
    if (EQ(route, len, "/auth/v4/info") || EQ(route, len, "/auth/v4")) {
        if (uid_len || token_len || !body_len) return 0;
        file = EQ(route,len,"/auth/v4/info") ? "info" : "login";
    } else if (!EQ(uid,uid_len,"fixture-uid")) return 0;
    else if (EQ(route, len, "/auth/v4/refresh")) {
        if (token_len || !contains(body, body_len, "\"RefreshToken\":\"fixture-refresh\"")) return 0;
        file = "refresh";
    } else {
        int change = EQ(route,len,"/mail/v4/messages/label") || EQ(route,len,"/mail/v4/messages/unlabel") ||
                     EQ(route,len,"/mail/v4/messages/read") || EQ(route,len,"/mail/v4/messages/unread");
        int create = EQ(route,len,"/contacts/v4/contacts");
        int modify = body_len && contains(route,len,"/contacts/v4/contacts/");
        if (!meta[0] && !!body_len != (EQ(route,len,"/auth/v4/2fa") || change || create || modify)) return 0;
        if (EQ(token, token_len, "expired-token")) {
            static const char denied[] = "{\"Code\":0}";
            if (capacity < sizeof(denied)-1) return 0;
            meta[0] = 401;
            memcpy(out, denied, sizeof(denied)-1);
            return sizeof(denied)-1;
        }
        if (!EQ(token,token_len,"fixture-access") && !EQ(token,token_len,"fixture-rotated")) return 0;
        if (meta[0]) {
            const char *flag="VM_FILTER_CAPTURE";
            if (EQ(route,len,"/core/v4/labels/grp") && meta[0]==3 && !body_len) {
                file="group_delete"; flag="VM_LABEL_CAPTURE";
            } else if (contains(route,len,"/core/v4/labels") && (meta[0]==1 || meta[0]==2)) {
                file=meta[0]==1?"label_create":"label_update"; flag="VM_LABEL_CAPTURE";
            } else if (create && meta[0]==1) {file="contact_bulk"; flag="VM_CONTACT_CAPTURE";}
            else if (contains(route,len,"/contacts/v4/contacts/emails/") && meta[0]==2) {
                file=contains(route,len,"unlabel")?"contact_unlabel":"contact_label"; flag="VM_CONTACT_CAPTURE";
            } else if (EQ(route,len,"/mail/v4/messages/delete") && meta[0]==2) {file="cleanup";flag="VM_CLEANUP_CAPTURE";} else
            if (EQ(route,len,"/mail/v4/messages/label") && meta[0]==2) file="filter_backfill"; else
            if (contains(route,len,"/events/sync") && meta[0]==2) {
                file="event_sync"; flag="VM_EVENT_CAPTURE";
            } else if (contains(route,len,"/calendar/v1/")) {
                file=contains(route,len,"/attendees/")?"rsvp":"calendar_admin"; flag="VM_EVENT_CAPTURE";
            } else if (contains(route,len,"/mail/v4/messages") && meta[0]==1) {
                file=EQ(route,len,"/mail/v4/messages")?"draft":"send"; flag="VM_MAIL_CAPTURE";
            } else if (contains(route,len,"/mail/v4/filters")) {
                file=meta[0]==1?"filter_create":meta[0]==3?"filter_delete":
                     contains(route,len,"/check")?"filter_check":contains(route,len,"/order")?"filter_order":
                     contains(route,len,"/enable")?"filter_enable":contains(route,len,"/disable")?"filter_disable":"filter_update";
            } else return 0;
            const char *capture=getenv(flag);
            if(capture && !strcmp(capture,"1")){
                char path[4096];
                int n=snprintf(path,sizeof path,"%s/%s.request",dir,file);
                if(n<0 || (size_t)n>=sizeof path) return 0;
                FILE *request=fopen(path,"wbx");
                if(!request) return 0;
                size_t written=body_len?fwrite(body,1,body_len,request):0;
                if(fclose(request) || written!=body_len) return 0;
            }
        }
        else if (contains(route,len,"/core/v4/keys?Email=")) file="keys";
        else if (contains(route,len,"/mail/v4/attachments/")) file="attachment";
        else if (EQ(route,len,"/mail/v4/filters")) {
            file="filters";
            char path[4096]; struct stat st;
            int n=snprintf(path,sizeof path,"%s/filter_disable.request",dir);
            if(n>0 && (size_t)n<sizeof path && !stat(path,&st)) {
                n=snprintf(path,sizeof path,"%s/filters_paused.json",dir);
                if(n>0 && (size_t)n<sizeof path && !stat(path,&st)) file="filters_paused";
            }
        }
        else if (EQ(route,len,"/auth/v4/2fa")) file = "totp";
        else if (EQ(route,len,"/core/v4/users")) file = "users";
        else if (EQ(route,len,"/core/v4/labels?Type=2")) {
            file="groups";
            char path[4096]; struct stat st;
            int n=snprintf(path,sizeof path,"%s/group_delete.request",dir);
            if(n>0 && (size_t)n<sizeof path && !stat(path,&st)) file="groups_after";
        }
        else if (contains(route,len,"/contacts/v4/contacts/export?") && getenv("VM_BULK")) {
            static _Thread_local char batch[48];
            unsigned page=0;
            char url[128];
            if(len>=sizeof url) return 0;
            memcpy(url,route,len);
            url[len]=0;
            if(sscanf(url,"/contacts/v4/contacts/export?Page=%u&PageSize=50",&page)!=1 || page>100) return 0;
            snprintf(batch,sizeof batch,"bulk%u",page);
            file=batch;
        }
        else if (contains(route,len,"/contacts/v4/contacts/export?")) file="contact_export";
        else if (getenv("VM_BULK") && contains(route,len,"/contacts/v4/contacts?Page=")) {
            static _Thread_local char index_name[48];
            unsigned page=0;
            char url[128];
            if(len>=sizeof url) return 0;
            memcpy(url,route,len);
            url[len]=0;
            if(sscanf(url,"/contacts/v4/contacts?Page=%u&PageSize=500",&page)!=1 || page>8) return 0;
            snprintf(index_name,sizeof index_name,"index%u",page);
            file=index_name;
        }
        else if (EQ(route,len,"/core/v4/labels?Type=1")) file = "labels";
        else if (EQ(route,len,"/core/v4/labels?Type=3")) {
            file="folders";
            if (getenv("VM_LABEL_CAPTURE") && getenv("VM_MAIL_PAGES")) {
                char path[4096];
                struct stat st;
                const char *operations[]={"label_create","label_update"};
                for (int i=0;i<2;i++) {
                    int n=snprintf(path,sizeof path,"%s/%s.request",dir,operations[i]);
                    if(n>0 && (size_t)n<sizeof path && !stat(path,&st))
                        file=i?"renamed_folders":"created_folders";
                }
            }
        }
        else if (EQ(route,len,"/mail/v4/messages/count")) file = "counts";
        else if (change) {
            if (!contains(body,body_len,"\"IDs\":[\"m1\"]")) return 0;
            if (EQ(route,len,"/mail/v4/messages/read")) file = "read";
            else if (EQ(route,len,"/mail/v4/messages/unread")) file = "unread";
            else if (EQ(route,len,"/mail/v4/messages/unlabel") && contains(body,body_len,"\"LabelID\":\"10\"")) file = "unflag";
            else if (contains(body,body_len,"\"LabelID\":\"10\"")) file = "flag";
            else if (contains(body,body_len,"\"LabelID\":\"3\"")) file = "trash";
            else if (contains(body,body_len,"\"LabelID\":\"4\"")) file = "spam";
            else if (contains(body,body_len,"\"LabelID\":\"6\"")) file = "archive";
            else if (contains(body,body_len,"\"LabelID\":\"0\"")) file = "inbox";
            else if (contains(body,body_len,"\"LabelID\":\"tag-id\"")) file = "tag";
            else if (contains(body,body_len,"\"LabelID\":\"folder-id\"")) file = "filed";
        }
        else if (EQ(route,len,"/mail/v4/messages/invite-sent")) file="invite-original";
        else if (contains(route,len,"/mail/v4/messages/")) file = "message";
        else if (contains(route,len,"/core/v4/addresses/canonical?")) file="canonical";
        else if (EQ(route,len,"/core/v4/addresses")) file = "addresses";
        else if (EQ(route,len,"/core/v4/keys/salts")) file = "salts";
        else if (EQ(route,len,"/calendar/v1")) file = "calendars";
        else if (contains(route,len,"/mail/v4/messages?")) {
            file="messages";
            if (getenv("VM_MAIL_PAGES")) {
                if (contains(route,len,"LabelID=7&")) file="sent";
                char path[4096];
                struct stat st;
                int n=snprintf(path,sizeof path,"%s/cleanup.request",dir);
                if(n>0 && (size_t)n<sizeof path && !stat(path,&st)) file="post_cleanup";
            }
        }
        else if (create || modify) {
            if (EQ(route,len,"/contacts/v4/contacts/delete")) {
                if (!contains(body,body_len,"\"IDs\":[")) return 0;
                file = "contact_delete";
            } else {
                if (!contains(body,body_len,"\"Cards\":[") || !contains(body,body_len,"BEGIN PGP SIGNATURE")) return 0;
                file = create ? "contact_create" : "contact_update";
            }
            const char *capture = getenv("VM_CONTACT_CAPTURE");
            if (capture && !strcmp(capture,"1")) {
                char path[4096];
                int n = snprintf(path,sizeof(path),"%s/%s.request",dir,file);
                if (n < 0 || (size_t)n >= sizeof(path)) return 0;
                FILE *request = fopen(path, "wbx");
                if (!request) return 0;
                size_t written = fwrite(body,1,body_len,request);
                if (fclose(request) || written != body_len) return 0;
            }
        }
        else if (contains(route,len,"/contacts/v4/contacts?")) file = "contacts";
        else if (contains(route,len,"/contacts/v4/contacts/emails?")) file = "emails";
        else if (EQ(route,len,"/contacts/v4/contacts/c2")) file="contact2";
        else if (contains(route,len,"/contacts/v4/contacts/")) file = "contact";
        else if (contains(route,len,"/busy-schedule")) file="busy";
        else if (EQ(route,len,"/calendar/v1/user-settings")) file="user_settings";
        else if (EQ(route,len,"/calendar/v1/invitations")) file="invitations";
        else if (contains(route,len,"/members/all")) file="members";
        else if (contains(route,len,"/invitations")) file="calendar_invitations";
        else if (contains(route,len,"/bootstrap")) file = "bootstrap";
        else if (contains(route,len,"/events?")) file = "events";
        else if (EQ(route,len,"/calendar/v1/fixture-calendar/events/detached-one")) file = "detached_one";
        else if (contains(route,len,"/events/")) {
            file="event";
            char path[4096]; struct stat st;
            int n=snprintf(path,sizeof path,"%s/rsvp.request",dir);
            if(n>0 && (size_t)n<sizeof path && !stat(path,&st)) file="post_rsvp";
        }
    }
    if (!file) return 0;
    const char *enroll = getenv("VM_ENROLL_FIXTURE");
    if (enroll && !strcmp(enroll, "1") && strcmp(file,"calendars")) {
        const char *steps[] = {"info", "login", "totp", "users", "addresses", "salts"};
        for (size_t i = 0; i < sizeof(steps)/sizeof(steps[0]); i++) {
            if (strcmp(file,steps[i])) continue;
            const char *mode=getenv("VM_MOCK_HV");
            if (mode && ((i==1 && !hv_len) || (i==3 && !strcmp(mode,"users")) ||
                         (i==5 && !strcmp(mode,"salts") && !hv_len))) {
                const char *response="{\"Code\":9001,\"Details\":{\"HumanVerificationMethods\":[\"captcha\"],\"HumanVerificationToken\":\"synthetic-verification\",\"WebUrl\":\"https://verify.proton.me/?fixture\"}}";
                if (!strcmp(mode,"reject")) response="{\"Code\":8002,\"Error\":\"PRIVATE\"}";
                if (!strcmp(mode,"invalid")) response="{\"Code\":12087,\"Error\":\"PRIVATE\"}";
                meta[0]=!strcmp(mode,"limit")?429:422;
                if (strlen(response)>capacity) return 0;
                memcpy(out,response,strlen(response));
                return strlen(response);
            }
            if (hv_len && i!=1 && i!=3 && i!=5) return 0;
            if (mode && i==3 && !hv_len) return 0;
            uint64_t count = vm_fixture_enroll((int)i+1,body,body_len,out,capacity);
            if (count) meta[0]=200;
            return count;
        }
        return 0;
    }
    char path[4096];
    int n = snprintf(path,sizeof(path),"%s/%s.json",dir,file);
    if (n < 0 || (size_t)n + sizeof(".status") > sizeof(path)) return 0;
    FILE *f = fopen(path, "rb");
    if (!f) return 0;
    struct sink sink = {out,0,capacity};
    char buf[8192];
    size_t nread;
    int ok = 1;
    while ((nread = fread(buf,1,sizeof(buf),f)) != 0) {
        if (receive(buf,1,nread,&sink)!=nread) { ok = 0; break; }
    }
    if (ferror(f)) ok = 0;
    fclose(f);
    if (!ok) { finish_mock(NULL,0); return 0; }
    unsigned status = 200;
    memcpy(path+n,".status",sizeof(".status"));
    f = fopen(path,"r");
    if (f) {
        unsigned delay=0;
        int fields=fscanf(f,"%u %u",&status,&delay);
        ok = fields >= 1;
        if (fields==2) meta[1]=delay;
        fclose(f);
        if (!ok) { finish_mock(NULL,0); return 0; }
    }
    meta[0] = status;
    return sink.used;
}

// Offline invites are handled by the owner fixture. Never dial an origin.
uint64_t vm_proton_invite(const uint8_t *origin,size_t olen,const uint8_t *proof,size_t plen,
                          uint8_t *out,size_t cap) {
    (void)origin; (void)olen; (void)proof; (void)plen; (void)out; (void)cap;
    return 0;
}
