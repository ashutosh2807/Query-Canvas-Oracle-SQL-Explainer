create or replace package body pkg_upd_from_source5 is
procedure tlm_nostro (p_repdt date, p_result out number) is
-- dependency - tlm_nostro
-- updates - tlm_nostro
-- frequency - daily
v_rcount number;
starting_time date:=sysdate;
begin
p_result:=0;
delete from tlm_nostro where report_date=p_repdt;
insert into tlm_nostro select a.*,null,null,null,null from ggtrreps.tlm_nostro a where report_date=p_repdt;
v_rcount:=SQL%ROWCOUNT;
commit;
merge into nostgpb a using
(select report_date,
sum(case when currency='USD' then nvl(usd_amount,0) else 0 end)/1000000 usd_amt,
sum(case when currency!='USD' then nvl(usd_amount,0) else 0 end)/1000000 mfc_amt
from tlm_nostro where report_date=p_repdt
group by report_date) b
on (a.report_date=p_repdt and a.report_date=b.report_date)
when matched then update set a.NOSTRO_USD=b.usd_amt, a.NOSTRO_MFC=b.mfc_amt
when not matched then insert values (b.report_date,b.usd_amt,b.mfc_amt,null,null,null,null);
commit;

merge into SULOG a using (select 'MUREX' dsource, p_repdt repdt,'pkg_upd_from_source.tlm_nostro' procname, 'SUCCESS' fstat from dual) b
on (a.source=b.dsource and a.report_date=b.repdt and a.PROCEDURE_NAME=b.procname)
when matched then update set a.run_date=sysdate, a.status=b.fstat, a.NO_OF_RECS=v_rcount,
a.RUN_STARTTIME=starting_time,a.RUN_TIME=(sysdate-starting_time) * 86400
when not matched then insert values (b.dsource, b.repdt, b.procname,sysdate,b.fstat,v_rcount,
starting_time,(sysdate-starting_time) * 86400);
commit;
p_result:=1;
exception
when others then
dbms_output.put_line(sqlerrm);
merge into SULOG a using (select 'MUREX' dsource, p_repdt repdt,'pkg_upd_from_source.tlm_nostro' procname, 'FAILED' fstat from dual) b
on (a.source=b.dsource and a.report_date=b.repdt and a.PROCEDURE_NAME=b.procname)
when matched then update set a.run_date=sysdate, a.status=b.fstat, a.NO_OF_RECS=v_rcount,
a.RUN_STARTTIME=starting_time,a.RUN_TIME=(sysdate-starting_time) * 86400
when not matched then insert values (b.dsource, b.repdt, b.procname,sysdate,b.fstat,v_rcount,
starting_time,(sysdate-starting_time) * 86400);
commit;
p_result:=0;
end tlm_nostro;
procedure rrate (p_repdt date, p_result out number) is
-- dependency - month_end_rbi_rates, VW_NOOP_MID_RATE/ noop_mid_rate
-- updates - rrate
-- frequency - daily
v_rcount number;
v_day varchar2(20);
v_repdt date:=p_repdt;
v_cnt number;
starting_time date:=sysdate;
begin
p_result:=0;
select count(*) into v_cnt from ggtrreps.CAL_HOL_DBF where m_cal_label like '%BMB%' and m_date=p_repdt;
select trim(to_char(p_repdt,'DAY')) into v_day from dual;
if v_day='SATURDAY' or nvl(v_cnt,0)>0 then
dbms_output.put_line('prev day');
v_repdt:=p_repdt - 1;
end if;
delete from rrate where report_date=p_repdt;
commit;
insert into rrate
select p_repdt m_month_end_date,m_currency,
(case when m_currency in ('PKR','JPY','KES','IDR','BDT') and nvl(m_rbi_rate,0) not between 0 and 1 then nvl(m_rbi_rate,0)/100 else nvl(m_rbi_rate,0) end) m_rbi_rate,
'RALOO' data_source
from GGTRREPS.month_end_rbi_rates where M_MONTH_END_DATE=v_repdt and
(m_month_end_date,m_currency) in
(select m_month_end_date,m_currency from GGTRREPS.month_end_rbi_rates where M_MONTH_END_DATE=v_repdt
minus
select m_month_end_date,m_currency from
GGTRREPS.month_end_rbi_rates where M_MONTH_END_DATE=v_repdt
group by m_month_end_date,m_currency having count(*)>1);
v_rcount:=SQL%ROWCOUNT;
commit;

insert into rrate
select p_repdt report_date,currency,
(case when currency in ('PKR','JPY','KES','IDR','BDT') and nvl(mid_rate,0) not between 0 and 1 then nvl(mid_rate,0)/100 else nvl(mid_rate,0) end) mid_rate,
'MID' data_source
from vw_mrate where report_date=v_repdt
and (report_date,trim(currency)) in
(select report_date,trim(currency) currency from vw_mrate where report_date=v_repdt
minus
select v_repdt report_date,trim(currency) from rrate where report_date=p_repdt
minus
select report_date,trim(currency) from vw_mrate where report_date=v_repdt group by report_date,trim(currency) having count(*)>1);
v_rcount:=nvl(v_rcount,0)+SQL%ROWCOUNT;
commit;

insert into rrate
select p_repdt mid_date,curr,
(case when curr in ('PKR','JPY','KES','IDR','BDT') and nvl(rate_3,0) not between 0 and 1 then nvl(rate_3,0)/100 else nvl(rate_3,0) end) rate_3,
'MID' data_source
from GGTRREPS.noop_mid_rate where MID_DATE=v_repdt
and (mid_date,trim(curr)) in
(select mid_date,trim(curr) from GGTRREPS.noop_mid_rate where MID_DATE=v_repdt
minus
select v_repdt report_date,trim(currency) from rrate where report_date=p_repdt
minus
select mid_date,trim(curr) from GGTRREPS.noop_mid_rate where MID_DATE=v_repdt group by mid_date,trim(curr) having count(*)>1);
v_rcount:=nvl(v_rcount,0)+SQL%ROWCOUNT;
commit;
merge into SULOG a using (select 'MUREX' dsource, p_repdt repdt,'pkg_upd_from_source.rrate' procname, 'SUCCESS' fstat from dual) b
on (a.source=b.dsource and a.report_date=b.repdt and a.PROCEDURE_NAME=b.procname)
when matched then update set a.run_date=sysdate, a.status=b.fstat, a.NO_OF_RECS=v_rcount,
a.RUN_STARTTIME=starting_time,a.RUN_TIME=(sysdate-starting_time) * 86400
when not matched then insert values (b.dsource, b.repdt, b.procname,sysdate,b.fstat,v_rcount,
starting_time,(sysdate-starting_time) * 86400);
commit;
p_result:=1;
exception
when others then
dbms_output.put_line(sqlerrm);
merge into SULOG a using (select 'MUREX' dsource, p_repdt repdt,'pkg_upd_from_source.rrate' procname, 'FAILED' fstat from dual) b
on (a.source=b.dsource and a.report_date=b.repdt and a.PROCEDURE_NAME=b.procname)
when matched then update set a.run_date=sysdate, a.status=b.fstat, a.NO_OF_RECS=v_rcount,
a.RUN_STARTTIME=starting_time,a.RUN_TIME=(sysdate-starting_time) * 86400
when not matched then insert values (b.dsource, b.repdt, b.procname,sysdate,b.fstat,v_rcount,
starting_time,(sysdate-starting_time) * 86400);
commit;
p_result:=0;
end rrate;
procedure ebr_sum (p_repdt date, p_result out number) is
-- dependency - tebr, OEBR, bcod
-- updates - EBRSUM
-- frequency - daily
v_rcount number;
v_basedate date;
v_cnt number;
v_cnt1 number;
v_cnt3 number;
V_CHKDT date;
starting_time date:=sysdate;
begin
p_result:=0;
select count(*) into v_cnt1 from eloadlog where (file_name like 'MISCEOD%' or file_name like 'MISCEOR%' or file_name like 'MISCPCFC%' or
file_name like 'adv%') and report_date=p_repdt and status='SUCCESS';
if nvl(v_cnt1,0)=4 then
v_basedate:=last_day(add_months(p_repdt,-1));
delete from ebrsum where report_date=p_repdt;
delete from ebrbrs where report_date=p_repdt;
delete from ECIFEX where report_date=p_repdt;
commit;
insert into ebrsum
select * from
(with ebr as
(select report_date,brcd,(case when trim(b.NEW_CIF) is not null then lpad(NEW_CIF,17,'0') else lpad(trim(custid),17,'0') end) custid,currency,
sum(case when filename='MISCPCFC' then nvl(fcamt,0) else 0 end) pcfcamt,
sum(case when filename!='MISCPCFC' then nvl(fcamt,0) else 0 end) ebramt,
sum(nvl(fcamt,0)) fcamt from
(select report_date,(case when b.mbrcd is not null then b.mbrcd else a.brcd end) brcd,filename,custid,currency,fcamt
from tebr a, CIFMBR b where a.custid=b.mcif(+) and report_date=p_repdt) a,
(select lpad(old_cif,17,'0') old_cif,lpad(NEW_CIF,17,'0') NEW_CIF from CIFDEDUP) b
where a.custid=b.old_cif(+)
group by report_date,brcd,(case when trim(b.NEW_CIF) is not null then lpad(NEW_CIF,17,'0') else lpad(trim(custid),17,'0') end),currency),
ofsaa as
(select report_date,brcd,(case when trim(new_cif) is not null then new_cif else lpad(trim(cif),17,'0') end) cif,
currency,sum(nvl(fcamt,0)) fcamt from
(select report_date,(case when b.mbrcd is not null then b.mbrcd else a.brcd end) brcd,cif,currency,fcamt,prod_code
from OEBR a, CIFMBR b where a.cif=b.mcif(+) and report_date=p_repdt) a,
(select lpad(old_cif,17,'0') old_cif,lpad(NEW_CIF,17,'0') NEW_CIF from CIFDEDUP) b
where lpad(trim(a.cif),17,'0')=b.old_cif(+)
and prod_code in (select BCODE from bcod where CODE_map2 in ('PCFC','EBR'))
group by report_date,brcd,(case when trim(new_cif) is not null then new_cif else lpad(trim(cif),17,'0') end),currency)
select a.report_date,a.brcd,a.cif,a.currency,b.pcfcamt,b.ebramt,b.fcamt tot_tfr,a.fcamt cbsamt,nvl(a.fcamt,0)+nvl(b.fcamt,0) diff,
(case when abs(nvl(a.fcamt,0)+nvl(b.fcamt,0))<10 then a.report_date else null end)
from ofsaa a,ebr b where a.report_date=b.report_date(+) and a.brcd=b.brcd(+) and a.cif=b.custid(+) and a.currency=b.currency(+)
union all
select b.report_date,b.brcd,b.custid,b.currency,b.pcfcamt,b.ebramt,b.fcamt tot_tfr,a.fcamt cbsamt,nvl(a.fcamt,0)+nvl(b.fcamt,0) diff,null
from ofsaa a,ebr b where a.report_date(+)=b.report_date and a.brcd(+)=b.brcd and a.cif(+)=b.custid and a.currency(+)=b.currency
and a.brcd is null)
where abs(nvl(tot_tfr,0))>0 or abs(nvl(cbsamt,0))>0;
commit;
insert into ECIFEX
with tf as
(select distinct cif,brcd from ebrsum where report_date=p_repdt and cbs_amount is null),
cb as
(select distinct report_date,cif,brcd from ebrsum where report_date=p_repdt and nvl(total_tfinance,0)=0)
select a.report_date,a.cif_cb,a.brcd_cb,b.cif_tf,b.brcd_tf from
(select report_date,cif cif_cb,brcd brcd_cb from cb where cif in (select cif from cb group by cif having count(*)=1)) a,
(select cif cif_tf,brcd brcd_tf from tf where cif in (select cif from tf group by cif having count(*)=1)) b
where a.cif_cb=b.cif_tf;
commit;
delete from ebrsum where report_date=p_repdt;
commit;

insert into ebrsum
select * from
(with ebr as
(select a.report_date,(case when nvl(b.cbs_brcd,0)>0 then b.cbs_brcd else brcd end) brcd,
(case when trim(c.NEW_CIF) is not null then lpad(NEW_CIF,17,'0') else lpad(trim(custid),17,'0') end) custid,currency,
sum(case when filename='MISCPCFC' then nvl(fcamt,0) else 0 end) pcfcamt,
sum(case when filename!='MISCPCFC' then nvl(fcamt,0) else 0 end) ebramt,
sum(nvl(fcamt,0)) fcamt from
(select report_date,(case when b.mbrcd is not null then b.mbrcd else a.brcd end) brcd,filename,custid,currency,fcamt
from tebr a, CIFMBR b where a.custid=b.mcif(+) and report_date=p_repdt) a,ECIFEX b,
(select lpad(old_cif,17,'0') old_cif,lpad(NEW_CIF,17,'0') NEW_CIF from CIFDEDUP) c
where a.custid=c.old_cif(+) and a.report_date=b.report_date(+) and lpad(trim(custid),17,'0')=b.cbs_cif(+)
group by a.report_date,(case when nvl(b.cbs_brcd,0)>0 then b.cbs_brcd else brcd end) ,
(case when trim(c.NEW_CIF) is not null then lpad(NEW_CIF,17,'0') else lpad(trim(custid),17,'0') end),currency),
ofsaa as
(select report_date,brcd,(case when trim(new_cif) is not null then new_cif else lpad(trim(cif),17,'0') end) cif,
currency,sum(nvl(fcamt,0)) fcamt from
(select report_date,(case when b.mbrcd is not null then b.mbrcd else a.brcd end) brcd,cif,currency,fcamt,prod_code
from OEBR a, CIFMBR b where a.cif=b.mcif(+) and report_date=p_repdt) a,
(select lpad(old_cif,17,'0') old_cif,lpad(NEW_CIF,17,'0') NEW_CIF from CIFDEDUP) b
where lpad(trim(a.cif),17,'0')=b.old_cif(+)
and prod_code in (select BCODE from bcod where CODE_map2 in ('PCFC','EBR'))
group by report_date,brcd,(case when trim(new_cif) is not null then new_cif else lpad(trim(cif),17,'0') end),currency)
select a.report_date,a.brcd,a.cif,a.currency,b.pcfcamt,b.ebramt,b.fcamt tot_tfr,a.fcamt cbsamt,nvl(a.fcamt,0)+nvl(b.fcamt,0) diff,
(case when abs(nvl(a.fcamt,0)+nvl(b.fcamt,0))<10 then a.report_date else null end)
from ofsaa a,ebr b where a.report_date=b.report_date(+) and a.brcd=b.brcd(+) and a.cif=b.custid(+) and a.currency=b.currency(+)
union all
select b.report_date,b.brcd,b.custid,b.currency,b.pcfcamt,b.ebramt,b.fcamt tot_tfr,a.fcamt cbsamt,nvl(a.fcamt,0)+nvl(b.fcamt,0) diff,null
from ofsaa a,ebr b where a.report_date(+)=b.report_date and a.brcd(+)=b.brcd and a.cif(+)=b.custid and a.currency(+)=b.currency
and a.brcd is null)
where abs(nvl(tot_tfr,0))>0 or abs(nvl(cbsamt,0))>0;
v_rcount:=SQL%ROWCOUNT;
commit;

insert into ebrsum
select * from
(with ebr as
(select a.report_date,(case when nvl(b.cbs_brcd,0)>0 then b.cbs_brcd else brcd end) brcd,
(case when trim(c.NEW_CIF) is not null then lpad(c.NEW_CIF,17,'0') else lpad(trim(custid),17,'0') end) custid,currency,
sum(case when filename='MISCPCFC' then nvl(fcamt,0) else 0 end) pcfcamt,
sum(case when filename!='MISCPCFC' then nvl(fcamt,0) else 0 end) ebramt,
sum(nvl(fcamt,0)) fcamt from tebr a,ECIFEX b,(select lpad(old_cif,17,'0') old_cif,lpad(NEW_CIF,17,'0') NEW_CIF from CIFDEDUP) c
where a.report_date=p_repdt and a.report_date=b.report_date(+) and lpad(trim(custid),17,'0')=b.cbs_cif(+) and a.custid=c.old_cif(+)
group by a.report_date,(case when nvl(b.cbs_brcd,0)>0 then b.cbs_brcd else brcd end),
(case when trim(c.NEW_CIF) is not null then lpad(c.NEW_CIF,17,'0') else lpad(trim(custid),17,'0') end),currency),
ofsaa as
(select report_date,brcd,lpad(trim(cif),17,'0') cif,currency,sum(nvl(fcamt,0)) fcamt from OEBR where report_date=p_repdt
and prod_code in (select BCODE from bcod where CODE_map2 in ('PCFC','EBR'))
group by report_date,brcd,lpad(trim(cif),17,'0'),currency)
select a.report_date,a.brcd,a.cif,a.currency,b.pcfcamt,b.ebramt,b.fcamt tot_tfr,a.fcamt cbsamt,nvl(a.fcamt,0)+nvl(b.fcamt,0) diff,(case when abs(nvl(a.fcamt,0)+nvl(b.fcamt,0))<10
then a.report_date else null end)
from ofsaa a,ebr b where a.report_date=b.report_date(+) and a.brcd=b.brcd(+) and a.cif=b.custid(+) and a.currency=b.currency(+)
union all
select b.report_date,b.brcd,b.custid,b.currency,b.pcfcamt,b.ebramt,b.fcamt tot_tfr,a.fcamt cbsamt,nvl(a.fcamt,0)+nvl(b.fcamt,0) diff,null
from ofsaa a,ebr b where a.report_date(+)=b.report_date and a.brcd(+)=b.brcd and a.cif(+)=b.custid and a.currency(+)=b.currency
and a.brcd is null)
where abs(nvl(tot_tfr,0))>0 or abs(nvl(cbsamt,0))>0;
v_rcount:=SQL%ROWCOUNT;
commit;
insert into ebrbrs
with t as
(select report_date,brcd,count(*) tot_no,sum(case when abs(nvl(difference,0))<10 then 1 else 0 end) aligned from ebrsum
where report_date=p_repdt group by report_date,brcd)
select report_date,brcd,tot_no,aligned,nvl(tot_no,0)-nvl(aligned,0) unaligned,
(case when nvl(tot_no,0)-nvl(aligned,0)=0 then p_repdt else null end) aligned_date,null from t;
commit;
select count(*) into v_cnt from ebrbrs where report_date=p_repdt;
if nvl(v_cnt,0)>0 then
merge into ebrbrs a using
(select a.brcd from
(select * from ebrbrs where report_date=v_basedate) a,(select * from ebrbrs where report_date=p_repdt) b
where a.brcd=b.brcd(+) and nvl(a.UNALIGNED,0)>0 and nvl(b.UNALIGNED,0)=0 and a.ALINGED_DATE is null) b
on (a.report_date=v_basedate and a.brcd=b.brcd)
when matched then update set a.ALINGED_DATE=p_repdt;
commit;
if p_repdt=v_basedate then
update ebrbrs set alinged_date=report_date where report_date=p_repdt and nvl(unaligned,0)=0;
end if;
end if;
merge into ebrsum a using (select * from ebrsum where report_date=p_repdt) b
on (a.report_date=last_day(add_months(p_repdt,-1)) and a.brcd=b.brcd and a.cif=b.cif and a.currency=b.currency and abs(nvl(a.difference,0))>0 and abs(nvl(b.difference,0))<10 and a.cif in
(select cif from ebrsum where report_date=last_day(add_months(p_repdt,-1)) and aligned_on is null))
when matched then update set a.aligned_on=b.report_date;
commit;
merge into ccus a using
(select * from cbcus where custid in
(select lpad(ltrim(custid,'0'),17,'0') custid from CBCUS
minus
select lpad(ltrim(custid,'0'),17,'0') custid from CCUS)
and ltrim(custid,'0123456789') is null) b
on (a.custid=b.custid)
when not matched then insert values (b.custid,b.cust_name);
commit;
select count(*) into v_cnt3 from repm where report_id in ('RM0001','RM0013');
if nvl(v_cnt3,0)=2 then
select max(report_date) into v_chkdt from repm where report_id in ('RM0001','RM0013');
if nvl(v_rcount,0)>0 and v_chkdt<p_repdt then
update repm set report_date=p_repdt where report_id in ('RM0001','RM0013');
commit;
end if;
end if;
merge into SULOG a using (select 'TFR_EXTRACT' dsource, p_repdt repdt,'pkg_upd_from_source.ebr_sum' procname, 'SUCCESS' fstat from dual) b
on (a.source=b.dsource and a.report_date=b.repdt and a.PROCEDURE_NAME=b.procname)
when matched then update set a.run_date=sysdate, a.status=b.fstat, a.NO_OF_RECS=v_rcount,
a.RUN_STARTTIME=starting_time,a.RUN_TIME=(sysdate-starting_time) * 86400
when not matched then insert values (b.dsource, b.repdt, b.procname,sysdate,b.fstat,v_rcount,
starting_time,(sysdate-starting_time) * 86400);
commit;
ELSE
merge into SULOG a using (select 'TFR_EXTRACT' dsource, p_repdt repdt,'pkg_upd_from_source.ebr_sum' procname, 'PRE-REQ FAILED' fstat from dual) b
on (a.source=b.dsource and a.report_date=b.repdt and a.PROCEDURE_NAME=b.procname)
when matched then update set a.run_date=sysdate, a.status=b.fstat, a.NO_OF_RECS=v_rcount,
a.RUN_STARTTIME=starting_time,a.RUN_TIME=(sysdate-starting_time) * 86400
when not matched then insert values (b.dsource, b.repdt, b.procname,sysdate,b.fstat,v_rcount,
starting_time,(sysdate-starting_time) * 86400);
commit;
end if;
p_result:=1;
exception
when others then
dbms_output.put_line(sqlerrm);
merge into SULOG a using (select 'TFR_EXTRACT' dsource, p_repdt repdt,'pkg_upd_from_source.ebr_sum' procname, 'FAILED' fstat from dual) b on (a.source=b.dsource and a.report_date=b.repdt and a.PROCEDURE_NAME=b.procname)
when matched then update set a.run_date=sysdate, a.status=b.fstat, a.NO_OF_RECS=v_rcount,
a.RUN_STARTTIME=starting_time,a.RUN_TIME=(sysdate-starting_time) * 86400
when not matched then insert values (b.dsource, b.repdt, b.procname,sysdate,b.fstat,v_rcount,
starting_time,(sysdate-starting_time) * 86400);
commit;
p_result:=0;
end ebr_sum;
procedure concox_sum (p_repdt date, p_result out number) is
-- dependency - tfwd, bglfwd, bcod
-- updates - fwdsum
-- frequency - daily
v_rcount number;
v_cnt1 number;
v_cnt3 number;
v_chkdt date;
starting_time date:=sysdate;
begin
p_result:=0;
select count(*) into v_cnt1 from eloadlog where (file_name like 'MISCCON%' or file_name like 'MISCCOX%' or file_name like 'BGL%')
and report_date=p_repdt and status='SUCCESS';
if nvl(v_cnt1,0)=3 then
delete from fwdsum where report_date=p_repdt;
commit;
insert into fwdsum
with tfrfwd as
(select report_date,brcd,currency,
sum(case when filename='MISCCON' then nvl(fcamt,0) else 0 end) con_amt,
sum(case when filename='MISCCOX' then nvl(fcamt,0) else 0 end) cox_amt,
sum(nvl(fcamt,0)) tot_amt
from tfwd where report_date=p_repdt
group by report_date,brcd,currency),
bfwd as
(select report_date,brcd,currency,sum(nvl(amount,0)) amount from bglfwd where report_date=p_repdt group by report_date,brcd,currency)
select a.report_date,a.brcd,a.currency,a.con_amt,a.cox_amt,a.tot_amt,b.amount,nvl(b.amount,0)-nvl(a.tot_amt,0) difference from tfrfwd a,bfwd b
where a.report_date=b.report_date(+) and a.brcd=b.brcd(+) and a.currency=b.currency(+) and (abs(nvl(a.tot_amt,0))>1 or abs(nvl(b.amount,0))>1)
union all
select b.report_date,b.brcd,b.currency,null con_amt,null cox_amt,null tot_amt,b.amount,nvl(b.amount,0)-nvl(a.tot_amt,0) difference from tfrfwd a,bfwd b
where a.report_date(+)=b.report_date and a.brcd(+)=b.brcd and a.currency(+)=b.currency and a.report_date is null and (abs(nvl(a.tot_amt,0))>1 or abs(nvl(b.amount,0))>1);
v_rcount:=SQL%ROWCOUNT;
commit;
select count(*) into v_cnt3 from repm where report_id='RM0002';
if nvl(v_cnt3,0)=1 then
select report_date into v_chkdt from repm where report_id='RM0002' and rownum<2;
if nvl(v_rcount,0)>0 and v_chkdt<p_repdt then
update repm set report_date=p_repdt where report_id='RM0002';
commit;
end if;
end if;
merge into SULOG a using (select 'TFR_EXTRACT' dsource, p_repdt repdt,'pkg_upd_from_source.concox_sum' procname, 'SUCCESS' fstat from dual) b
on (a.source=b.dsource and a.report_date=b.repdt and a.PROCEDURE_NAME=b.procname)
when matched then update set a.run_date=sysdate, a.status=b.fstat, a.NO_OF_RECS=v_rcount,
a.RUN_STARTTIME=starting_time,a.RUN_TIME=(sysdate-starting_time) * 86400
when not matched then insert values (b.dsource, b.repdt, b.procname,sysdate,b.fstat,v_rcount,
starting_time,(sysdate-starting_time) * 86400);
commit;
else
merge into SULOG a using (select 'TFR_EXTRACT' dsource, p_repdt repdt,'pkg_upd_from_source.concox_sum' procname, 'PRE-REQ FAILED' fstat from dual) b
on (a.source=b.dsource and a.report_date=b.repdt and a.PROCEDURE_NAME=b.procname)
when matched then update set a.run_date=sysdate, a.status=b.fstat, a.NO_OF_RECS=v_rcount,
a.RUN_STARTTIME=starting_time,a.RUN_TIME=(sysdate-starting_time) * 86400
when not matched then insert values (b.dsource, b.repdt, b.procname,sysdate,b.fstat,v_rcount,
starting_time,(sysdate-starting_time) * 86400);
commit;
end if;
p_result:=1;
exception
when others then
dbms_output.put_line(sqlerrm);
merge into SULOG a using (select 'TFR_EXTRACT' dsource, p_repdt repdt,'pkg_upd_from_source.concox_sum' procname, 'FAILED' fstat from dual) b on (a.source=b.dsource and a.report_date=b.repdt and a.PROCEDURE_NAME=b.procname)
when matched then update set a.run_date=sysdate, a.status=b.fstat, a.NO_OF_RECS=v_rcount,
a.RUN_STARTTIME=starting_time,a.RUN_TIME=(sysdate-starting_time) * 86400
when not matched then insert values (b.dsource, b.repdt, b.procname,sysdate,b.fstat,v_rcount,
starting_time,(sysdate-starting_time) * 86400);
commit;
p_result:=0;
end concox_sum;
procedure fedai (p_repdt date, p_result out number) is
-- dependency - fedai_rates
-- updates - MMFN
-- frequency - daily
v_cnt number;
v_rcount number;
v_day varchar2(20);
v_repdt date:=p_repdt;
starting_time date:=sysdate;
begin
p_result:=0;
select trim(to_char(p_repdt,'DAY')) into v_day from dual;
if v_day='SATURDAY' then
v_repdt:=p_repdt - 1;
end if;
merge into fedai_rates a using
(select p_repdt reportdate,rate_usd_spot,VAR_USD1M_99PER_10D_1M,VAR_USD1M_99PER_10D_3M,VAR_USD1M_99PER_10D_6M
from ggtrreps.fedai_rates where reportdate=v_repdt) b on
(a.report_date=b.reportdate)
when matched then update set a.RATE_USD_SPOT=b.RATE_USD_SPOT, a.VAR_USD1M_99PER_10D_1M=b.VAR_USD1M_99PER_10D_1M,
a.VAR_USD1M_99PER_10D_3M=b.VAR_USD1M_99PER_10D_3M, a.VAR_USD1M_99PER_10D_6M=b.VAR_USD1M_99PER_10D_6M
when not matched then insert values (b.reportdate,b.RATE_USD_SPOT,b.VAR_USD1M_99PER_10D_1M,b.VAR_USD1M_99PER_10D_3M,
b.VAR_USD1M_99PER_10D_6M);
v_rcount:=SQL%ROWCOUNT;
commit;
select count(*) into v_cnt from fedai_rates where report_date=p_repdt;
if nvl(v_cnt,0)>0 then
merge into SULOG a using (select 'MUREX' dsource, p_repdt repdt,'pkg_upd_from_source.fedai' procname, 'SUCCESS' fstat from dual) b
on (a.source=b.dsource and a.report_date=b.repdt and a.PROCEDURE_NAME=b.procname)
when matched then update set a.run_date=sysdate, a.status=b.fstat, a.NO_OF_RECS=v_rcount,
a.RUN_STARTTIME=starting_time,a.RUN_TIME=(sysdate-starting_time) * 86400
when not matched then insert values (b.dsource, b.repdt, b.procname,sysdate,b.fstat,v_rcount,
starting_time,(sysdate-starting_time) * 86400);
commit;
else
merge into SULOG a using (select 'MUREX' dsource, p_repdt repdt,'pkg_upd_from_source.fedai' procname, 'FAILED' fstat from dual) b
on (a.source=b.dsource and a.report_date=b.repdt and a.PROCEDURE_NAME=b.procname)
when matched then update set a.run_date=sysdate, a.status=b.fstat, a.NO_OF_RECS=v_rcount,
a.RUN_STARTTIME=starting_time,a.RUN_TIME=(sysdate-starting_time) * 86400
when not matched then insert values (b.dsource, b.repdt, b.procname,sysdate,b.fstat,v_rcount,
starting_time,(sysdate-starting_time) * 86400);
commit;
end if;
p_result:=1;
exception
when others then
dbms_output.put_line(sqlerrm);
merge into SULOG a using (select 'MUREX' dsource, p_repdt repdt,'pkg_upd_from_source.fedai' procname, 'FAILED' fstat from dual) b
on (a.source=b.dsource and a.report_date=b.repdt and a.PROCEDURE_NAME=b.procname)
when matched then update set a.run_date=sysdate, a.status=b.fstat, a.NO_OF_RECS=v_rcount,
a.RUN_STARTTIME=starting_time,a.RUN_TIME=(sysdate-starting_time) * 86400
when not matched then insert values (b.dsource, b.repdt, b.procname,sysdate,b.fstat,v_rcount,
starting_time,(sysdate-starting_time) * 86400);
commit;
p_result:=0;
end fedai;

procedure boefcsb (p_repdt date, p_result out number) is
-- dependency - CBSWEEKLY,BOEFCSB, CBBF
-- updates - BOESUMM
-- frequency - daily
v_wstatus number;
v_eoustatus number;
v_eosstatus number;
v_bidstatus number;
v_cnt number;
v_rcount number;
v_cnt1 number;
starting_time date:=sysdate;
begin
p_result:=0;
select count(*) into v_cnt1 from eloadlog where (file_name like 'BILL_ITTSS%' or file_name like 'MISCEOS%'
or file_name like 'MISCEOU%' or file_name like 'NW999901.CWP%') and report_date=p_repdt and status='SUCCESS';
if nvl(v_cnt1,0)=4 then
delete from CBBF where reportdate=p_repdt and nvl(outstanding,0)=0;
commit;
delete from boefcsbt;
insert into boefcsbt select * from BOEFCSB where reportdate=p_repdt;
commit;
delete from BOEFCSB where reportdate=p_repdt;
merge into boefcsbt a using
(select distinct brcd,accountid from cbbf where reportdate=p_repdt and abs(nvl(outstanding,0))>0) b
on (a.reportdate=p_repdt and a.accountid=b.accountid)
when matched then update set a.brcd=b.brcd;
insert into BOEFCSB
select reportdate,brcd,type,cif,accountid,sum(nvl(billamount,0)) billamount from BOEFCSBt where reportdate=p_repdt
group by reportdate,brcd,type,cif,accountid;
commit;
merge into CBBF a using
(select reportdate,brcd,(case when type='EOU' then 'BOE' else 'FCSB' end) ctype,cif,accountid,sum(nvl(billamount,0)) billamt
from BOEFCSB where reportdate=p_repdt group by reportdate,brcd,(case when type='EOU' then 'BOE' else 'FCSB' end),cif,accountid) b
on (a.reportdate=p_repdt and a.brcd=b.brcd and a.cif=b.cif and a.CTYPE=b.ctype and a.accountid=b.accountid)
when matched then update set a.TFR_BILLAMT=b.billamt
when not matched then insert values (b.reportdate,b.brcd,b.cif,null,b.ctype,b.accountid,null,b.billamt);
dbms_output.put_line('stage 1.1');
delete BOESUMM where reportdate=p_repdt;
insert into BOESUMM (reportdate,brcd,weekly_boe,weekly_fcsb)
select reportdate,brcd,sum(case when grid_code='0A13K' then nvl(grid_amount,0) else 0 end) boe_amt,
sum(case when grid_code='0A13M' then nvl(grid_amount,0) else 0 end) fcsb_amt
from CBSWEEKLY where reportdate=p_repdt group by reportdate,brcd;
commit;
dbms_output.put_line('stage 1.2');
merge into BOESUMM a using (select reportdate,brcd,sum(case when type='EOU' then nvl(billamount,0) else 0 end) boe_amt,
sum(case when type='EOS' then nvl(billamount,0) else 0 end) fcsb_amt from BOEFCSB where reportdate=p_repdt group by reportdate,brcd) b
on (a.reportdate=p_repdt and a.reportdate=b.reportdate and a.brcd=b.brcd)
when matched then update set a.TFR_BOE=b.boe_amt,a.TFR_FCSB=b.fcsb_amt
when not matched then insert (reportdate,brcd,TFR_BOE,TFR_FCSB) values (b.reportdate,b.brcd,b.boe_amt,b.fcsb_amt);
dbms_output.put_line('stage 1.3');
merge into BOESUMM a using (select reportdate,brcd,sum(case when CTYPE='BOE' then nvl(OUTSTANDING,0) else 0 end) boe_amt,
sum(case when CTYPE='FCSB' then nvl(OUTSTANDING,0) else 0 end) fcsb_amt from CBBF where reportdate=p_repdt group by reportdate,brcd) b
on (a.reportdate=p_repdt and a.reportdate=b.reportdate and a.brcd=b.brcd)
when matched then update set a.CBS_BOE=b.boe_amt,a.CBS_FCSB=b.fcsb_amt
when not matched then insert (reportdate,brcd,CBS_BOE,CBS_FCSB) values (b.reportdate,b.brcd,b.boe_amt,b.fcsb_amt);
commit;
dbms_output.put_line('stage 1.4');
UPDATE BOESUMM set DIFF_BOE=nvl(WEEKLY_BOE,0)-nvl(TFR_BOE,0),DIFF_FCSB=nvl(WEEKLY_FCSB,0)-nvl(TFR_FCSB,0) where reportdate=p_repdt;
commit;
update BOESUMM set DIFF_TOTAL=nvl(DIFF_BOE,0)+nvl(DIFF_FCSB,0) where reportdate=p_repdt;
select count(*) into v_wstatus from CBSWEEKLY where reportdate=p_repdt;
select count(*) into v_eoustatus from BOEFCSB where reportdate=p_repdt and type='EOU';
select count(*) into v_eosstatus from BOEFCSB where reportdate=p_repdt and type='EOS';
select count(*) into v_bidstatus from CBBF where reportdate=p_repdt and nvl(OUTSTANDING,0)>0;
if nvl(v_wstatus,0)>100 and v_eoustatus>50 and v_eosstatus>50 and v_bidstatus>50 then
update BOEHEAD set reportdate=p_repdt, FORCE_RUN_REPDT='N';
commit;
pr_boefcsb_brrep(p_repdt,v_cnt);
v_rcount:=nvl(v_wstatus,0)+nvl(v_eoustatus,0)+nvl(v_eosstatus,0)+nvl(v_bidstatus,0);
update REPM SET report_date=p_repdt where report_id='RM0083';
commit;
else
dbms_output.put_line('ALL FILES DO NOT EXIST!!');
end if;
dbms_output.put_line('stage 1.5');
merge into SULOG a using (select 'TFR_EXTRACT' dsource, p_repdt repdt,'pkg_upd_from_source.boefcsb' procname, 'SUCCESS' fstat from dual) b
on (a.source=b.dsource and a.report_date=b.repdt and a.PROCEDURE_NAME=b.procname)
when matched then update set a.run_date=sysdate, a.status=b.fstat, a.NO_OF_RECS=v_rcount,
a.RUN_STARTTIME=starting_time,a.RUN_TIME=(sysdate-starting_time) * 86400
when not matched then insert values (b.dsource, b.repdt, b.procname,sysdate,b.fstat,v_rcount,
starting_time,(sysdate-starting_time) * 86400);
commit;
else
merge into SULOG a using (select 'TFR_EXTRACT' dsource, p_repdt repdt,'pkg_upd_from_source.boefcsb' procname, 'PRE-REQ FAILED' fstat from dual) b
on (a.source=b.dsource and a.report_date=b.repdt and a.PROCEDURE_NAME=b.procname)
when matched then update set a.run_date=sysdate, a.status=b.fstat, a.NO_OF_RECS=v_rcount,
a.RUN_STARTTIME=starting_time,a.RUN_TIME=(sysdate-starting_time) * 86400
when not matched then insert values (b.dsource, b.repdt, b.procname,sysdate,b.fstat,v_rcount,
starting_time,(sysdate-starting_time) * 86400);
commit;
end if;
p_result:=1;
exception
when others then
dbms_output.put_line(sqlerrm);
merge into SULOG a using (select 'TFR_EXTRACT' dsource, p_repdt repdt,'pkg_upd_from_source.boefcsb' procname, 'FAILED' fstat from dual) b
on (a.source=b.dsource and a.report_date=b.repdt and a.PROCEDURE_NAME=b.procname)
when matched then update set a.run_date=sysdate, a.status=b.fstat, a.NO_OF_RECS=v_rcount,
a.RUN_STARTTIME=starting_time,a.RUN_TIME=(sysdate-starting_time) * 86400
when not matched then insert values (b.dsource, b.repdt, b.procname,sysdate,b.fstat,v_rcount,
starting_time,(sysdate-starting_time) * 86400);
commit;
p_result:=0;
end boefcsb;
procedure gmuk_daily_profit (p_repdt date, p_result out number) is
-- dependency - CBSWEEKLY,BOEFCSB, CBBF, VW_GDPSL
-- updates - BOESUMM
-- frequency - daily
v_cnt number;
v_cnt1 number;
v_cnt2 number;
v_cnt3 number;
v_cnt4 number;
v_cnt5 number;
v_cnt6 number;
v_cnt7 number;
v_cnt8 number;
v_amt number;
v_amt1 number;
v_amt2 number;
v_cn1 number;
v_cn2 number;
v_cn3 number;
v_day varchar2(20);
v_rcount number;
starting_time date:=sysdate;
begin
p_result:=0;
select upper(to_char(p_repdt,'day')) into v_day from dual;
select count(*) into v_cn1 from ggtrreps.master_acc_incr_fxder where trunc(genrate_date)=p_repdt and trunc(genrate_date)<>trunc(system_date);
select count(*) into v_cn2 from ggtrreps.master_acc_incr_fxder where trunc(genrate_date)>p_repdt;

select count(*) into v_cnt1 from sulog where report_date=p_repdt and procedure_name in ('pkg_upd_from_source.fxtp_rep',
'pkg_upd_from_source.odbill','pkg_upd_from_source.stored_pl','pkg_upd_from_source.spotrate','pkg_upd_from_source.forwards')
and status='SUCCESS' and nvl(no_of_recs,0)>0;
select count(*) into v_cn3 from sulog where report_date=p_repdt and procedure_name in ('pkg_upd_from_source.unflown_fx')
and status='SUCCESS' and nvl(no_of_recs,0)>0;
select count(*) into v_cnt5 from corebal where report_date=p_repdt and office='FD';
select count(*) into v_cnt6 from VW_GDPSL where report_date=p_repdt;
if (nvl(v_cnt1,0)=5 and nvl(v_cnt5,0)>0 and nvl(v_cnt6,0)>0 and nvl(v_cn3,0)=1) or (nvl(v_cnt1,0)=5 and nvl(v_cnt5,0)>0 and nvl(v_cnt6,0)>0 and nvl(v_cn1,0)=0 and nvl(v_cn2,0)>0) then
delete from GDPTBAL where reportdate=p_repdt;
insert into GDPTBAL select report_date,GLCC_CODE,CURRENCY,CREDIT_AMT,DEBIT_AMT,NET_AMT,null,null,null,null,null,null,null,null,null
from corebal where report_date=p_repdt and office='FD';
update GDPTBAL set CL_BAL=nvl(CL_BAL,0)-1 where reportdate=p_repdt and glcc_code!='5000000000';
v_rcount:=SQL%ROWCOUNT;
commit;
dbms_output.put_line('STAGE 1');
merge into GDPTBAL a using (select * from VW_GDPSL where report_date=p_repdt) b
on (a.reportdate=p_repdt and a.reportdate=b.report_date and (a.glcc_code=b.glcc) and a.curr=b.currency)
when matched then update set a.OTH_ADJ=b.amount;
commit;
dbms_output.put_line('STAGE 2');
if p_repdt=last_day(p_repdt) or (v_day='SATURDAY' and p_repdt+1=last_day(p_repdt)) then
-- for month-end
merge into GDPTBAL a using (select * from rrate where report_date=p_repdt) b
on (a.reportdate=p_repdt and a.reportdate=b.report_date and (case when a.curr='ACD' then 'USD' else a.curr end)=b.currency)
when matched then update set a.CONV_RATE=(case when b.currency in ('PKR','JPY','KES','IDR','BDT') and nvl(b.rate,0) not between 0 and 1
then nvl(b.rate,0)/100 else nvl(b.rate,0) end);
else
-- for other than month-end
merge into GDPTBAL a using (select * from SPOTRATE where report_date=p_repdt) b
on (a.reportdate=p_repdt and a.REPORTDATE=b.report_date and trim(b.UNDERLYING_CURR)='INR'
and (case when a.curr='ACD' then 'USD' else a.curr end)=trim(b.BASE_CURRENCY))
when matched then update set a.CONV_RATE=(case when b.BASE_CURRENCY in ('PKR','JPY','KES','IDR','BDT') and nvl(b.MID_RATE,0) not between 0 and 1
then nvl(b.MID_RATE,0)/100 else nvl(b.MID_RATE,0) end);
end if;
update GDPTBAL set CONV_RATE=1 where reportdate=p_repdt and curr='INR';
commit;
dbms_output.put_line('STAGE 3');
--delete from GMUK_DPROFIT_UNFLOWN where reportdate=p_repdt;
--commit;
merge into GDPTBAL a using
(select cgl_number,currency,sum(case when drcr='DR' then nvl(amount,0) else 0 end) dr_amt,
sum(case when drcr='CR' then nvl(amount,0) else 0 end) cr_amt
from GDPUFLOWFX where reportdate=p_repdt
group by cgl_number,currency) b
on (a.reportdate=p_repdt and a.glcc_code=b.cgl_number and a.curr=b.currency)
when matched then update set a.DR_UNFLOWN=b.dr_amt, a.CR_UNFLOWN=b.cr_amt;
commit;
dbms_output.put_line('STAGE 4');
update GDPTBAL set clbal_aft_unflown=nvl(cl_bal,0)+nvl(cr_unflown,0)-nvl(dr_unflown,0) where reportdate=p_repdt;
commit;
update GDPTBAL set clbal_net=(case when abs(nvl(oth_adj,0))>0 then nvl(oth_adj,0) else clbal_aft_unflown end) where reportdate=p_repdt;
commit;
update GDPTBAL set cl_bal_adj_inr = nvl(clbal_net,0) * nvl(conv_rate,0) where reportdate=p_repdt;
commit;
merge into GDPTBAL a using (select * from GDPGL where CGL_CODE!='8051080690') b on (a.reportdate=p_repdt and a.glcc_code=b.CGL_CODE) when matched
then update set a.comp_code=b.COMP_CODE, a.prof_code=b.PROF_CODE;
update GDPTBAL set prof_code='3.11' where reportdate=p_repdt and glcc_code='7997505015' and prof_code='3.06' and curr='USD';
update GDPTBAL set prof_code='3.12' where reportdate=p_repdt and glcc_code='8997505001' and prof_code='3.10' and curr='USD';
update GDPTBAL set prof_code='11' where reportdate=p_repdt and glcc_code='5000000000' and curr='INR';
commit;
dbms_output.put_line('STAGE 5');

delete from GDPREP where reportdate=p_repdt;
insert into GDPREP select p_repdt repdt,slno,code,null from GMUK_DPROFIT_MASTER;
commit;
merge into GDPREP a using
(select prof_code,sum(nvl(cl_bal_adj_inr,0)) amt from GDPTBAL where reportdate=p_repdt and prof_code is not null group by prof_code) b
on (a.reportdate=p_repdt and a.code=b.prof_code) when matched then update set a.amount=b.amt;
commit;
update GDPREP set amount=-889.8110000000 where reportdate=p_repdt and code='3.09';
commit;
dbms_output.put_line('STAGE 6');
--select sum(nvl(mtm_amount,0)) into v_amt1 from mfwd where report_date=p_repdt and M_TRN_GRP<>'FUT' and counterparty_type!='BANK'; -- 3.14
select sum((nvl(mtm_amount,0)/get_rbi_rate(repdt,M_TP_FXBASE)) * nvl(b.M_H_ACC_HIS,0)) into v_amt1 from mfwd a, fxtprep b,
(select max(report_date) repdt from rrate where report_date<=p_repdt and data_source='RALOO'
and trim(to_char(report_date,'DAY')) not in ('SUNDAY','SATURDAY')) c
where a.report_date=p_repdt and a.M_TRN_GRP<>'FUT' and a.counterparty_type!='BANK'
and a.report_date=b.report_date(+) and a.deal_no=b.trade_number(+);
SELECT sum(nvl(mtm_pv,0)) into v_amt FROM odbill where report_date=p_repdt and trans_type='BN' and buysell_flag='B'
and (currency1='INR' or currency2='INR');
select sum(nvl(mtm_amount,0)) into v_amt2 from mbill where report_date=p_repdt;
v_amt:=v_amt + v_amt2;
update GDPREP set amount=v_amt1 where reportdate=p_repdt and code='3.14';
update GDPREP set amount=v_amt where reportdate=p_repdt and code='3.15';
commit;
dbms_output.put_line('STAGE 7');
update GDPREP set amount=(select sum(nvl(amount,0)) from GDPREP where reportdate=p_repdt and code like '1.%')
where reportdate=p_repdt and code='1';
update GDPREP set amount=(select sum(nvl(amount,0)) from GDPREP where reportdate=p_repdt and code like '2.%')
where reportdate=p_repdt and code='2';
update GDPREP set amount=(select sum(nvl(amount,0)) from GDPREP where reportdate=p_repdt and code like '3.%')
where reportdate=p_repdt and code='3';
commit;
update GDPREP set amount=(select sum(nvl(amount,0)) from GDPREP where reportdate=p_repdt and code='1')
where reportdate=p_repdt and code='A';
update GDPREP set amount=(select sum(nvl(amount,0)) from GDPREP where reportdate=p_repdt and code in ('3','4','5','6','7','8','9'))
where reportdate=p_repdt and code='B';
update GDPREP set amount=(select sum(nvl(amount,0)) from GDPREP where reportdate=p_repdt and code in ('A','B'))
where reportdate=p_repdt and code='E(A+B)';
update GDPREP set amount=(select sum(nvl(amount,0)) from GDPREP where reportdate=p_repdt and code='2')
where reportdate=p_repdt and code='C';
update GDPREP set amount=(select sum(nvl(amount,0)) from GDPREP where reportdate=p_repdt and code in ('10','11','13'))
where reportdate=p_repdt and code='D';
dbms_output.put_line('STAGE 8');
update GDPREP set amount=(select sum(nvl(amount,0)) from GDPREP where reportdate=p_repdt and code in ('C','D'))
where reportdate=p_repdt and code='F(C+D)';
select sum(nvl(amount,0)) into v_amt from GDPREP where reportdate=p_repdt and code in ('E(A+B)');
select sum(nvl(amount,0)) into v_amt1 from GDPREP where reportdate=p_repdt and code in ('F(C+D)');
update GDPREP set amount=nvl(v_amt,0)+nvl(v_amt1,0)
where reportdate=p_repdt and code='E-F';
commit;
delete from GDPREPT where reportdate=p_repdt;
commit;
insert into GDPREPT select p_repdt repdate,slno,MAPFLD,GSLNO,SLNO1,GSLN,null from GDPREPM;
commit;
merge into GDPREPT a using (select * from GDPREP where reportdate=p_repdt) b
on (a.reportdate=b.reportdate and a.mapfld=b.slno) when matched then update set a.amount=b.amount;
commit;
dbms_output.put_line('STAGE 9');
select sum(nvl(amount,0)) into v_amt from GDPREP where reportdate=p_repdt and slno in (30,32);
update GDPREPT set amount=v_amt where reportdate=p_repdt and slno=24;
select sum(nvl(amount,0)) into v_amt from GDPREP where reportdate=p_repdt and trim(slno) in ('28','29','30','31','32','33','34');
update GDPREPT set amount=v_amt where reportdate=p_repdt and slno=29;
select sum(nvl(amount,0)) into v_amt from GDPREP where reportdate=p_repdt and trim(code) in ('10','11','13');
update GDPREPT set amount=v_amt where reportdate=p_repdt and slno=35;
select sum(nvl(amount,0)) into v_amt from GDPREP where reportdate=p_repdt and trim(code) in ('3.01');
update GDPREPT set amount=v_amt where reportdate=p_repdt and slno=81;
select sum(nvl(amount,0)) into v_amt from GDPREP where reportdate=p_repdt and trim(code) in ('3.08', '3.09', '3.13', '3.14', '3.15');
update GDPREPT set amount=v_amt where reportdate=p_repdt and slno=82;
select sum(nvl(amount,0)) into v_amt from GDPREP where reportdate=p_repdt and trim(code) in ('3.02', '3.03', '3.07');
update GDPREPT set amount=v_amt where reportdate=p_repdt and slno=83;
select sum(nvl(amount,0)) into v_amt from GDPREP where reportdate=p_repdt and trim(code) in ('3.05', '3.06', '3.10', '3.11', '3.12', '3.16');
update GDPREPT set amount=v_amt where reportdate=p_repdt and slno=84;
select sum(nvl(amount,0)) into v_amt from GDPREPT where reportdate=p_repdt and slno in (81,82,83,84);
update GDPREPT set amount=v_amt where reportdate=p_repdt and slno=85;
commit;
dbms_output.put_line('STAGE 10');
if p_repdt=last_day(p_repdt) or (v_day='SATURDAY' and p_repdt+1=last_day(p_repdt)) then
merge into GDPREPT a using (select * from rrate where report_date=p_repdt) b on (a.reportdate=p_repdt and a.reportdate=b.report_date and
b.currency in ('USD','GBP','EUR','AUD','JPY') and trim(a.gsln)=trim(b.currency) and a.slno in (75,76,77,78,79))
when matched then update set a.amount=(case when b.currency in ('PKR','JPY','KES','IDR','BDT') and nvl(b.rate,0) not between 0 and 1
then nvl(b.rate,0)/100 else nvl(b.rate,0) end);
commit;
else
merge into GDPREPT a using (select * from SPOTRATE where report_date=p_repdt AND UNDERLYING_CURR='INR') b on (a.reportdate=p_repdt and a.reportdate=b.report_date and
b.BASE_CURRENCY in ('USD','GBP','EUR','AUD','JPY') and trim(a.gsln)=trim(b.BASE_CURRENCY) and a.slno in (75,76,77,78,79))
when matched then update set a.amount=(case when b.BASE_CURRENCY in ('PKR','JPY','KES','IDR','BDT') and nvl(b.MID_RATE,0) not between 0 and 1
then nvl(b.MID_RATE,0)/100 else nvl(b.MID_RATE,0) end);
commit;
end if;
dbms_output.put_line('STAGE 11');
merge into SULOG a using (select 'TFR_EXTRACT' dsource, p_repdt repdt,'pkg_upd_from_source.gmuk_daily_profit' procname, 'SUCCESS' fstat from dual) b
on (a.source=b.dsource and a.report_date=b.repdt and a.PROCEDURE_NAME=b.procname)
when matched then update set a.run_date=sysdate, a.status=b.fstat, a.NO_OF_RECS=v_rcount,
a.RUN_STARTTIME=starting_time,a.RUN_TIME=(sysdate-starting_time) * 86400
when not matched then insert values (b.dsource, b.repdt, b.procname,sysdate,b.fstat,v_rcount,
starting_time,(sysdate-starting_time) * 86400);
commit;
if nvl(v_rcount,0)>0 then
update repm set report_date=p_repdt where report_id='RM0085';
commit;
end if;
else
merge into SULOG a using (select 'TFR_EXTRACT' dsource, p_repdt repdt,'pkg_upd_from_source.gmuk_daily_profit' procname, 'PRE-REQ FAILED' fstat from dual) b
on (a.source=b.dsource and a.report_date=b.repdt and a.PROCEDURE_NAME=b.procname)
when matched then update set a.run_date=sysdate, a.status=b.fstat, a.NO_OF_RECS=v_rcount,
a.RUN_STARTTIME=starting_time,a.RUN_TIME=(sysdate-starting_time) * 86400
when not matched then insert values (b.dsource, b.repdt, b.procname,sysdate,b.fstat,v_rcount,
starting_time,(sysdate-starting_time) * 86400);
commit;
end if;
p_result:=1;
exception
when others then
dbms_output.put_line(sqlerrm);
merge into SULOG a using (select 'TFR_EXTRACT' dsource, p_repdt repdt,'pkg_upd_from_source.gmuk_daily_profit' procname, 'FAILED' fstat from dual) b
on (a.source=b.dsource and a.report_date=b.repdt and a.PROCEDURE_NAME=b.procname)
when matched then update set a.run_date=sysdate, a.status=b.fstat, a.NO_OF_RECS=v_rcount,
a.RUN_STARTTIME=starting_time,a.RUN_TIME=(sysdate-starting_time) * 86400
when not matched then insert values (b.dsource, b.repdt, b.procname,sysdate,b.fstat,v_rcount,
starting_time,(sysdate-starting_time) * 86400);
commit;
p_result:=0;
end gmuk_daily_profit;
procedure not_accounted (p_repdt date default trunc(sysdate-1)) is
v_cnt number;
v_rcount number;
starting_time date:=sysdate;
begin
select count(*) into v_cnt from mfxuacct where report_date=p_repdt;
if nvl(v_cnt,0)>0 then
delete from mfxuacct where report_date=p_repdt;
end if;
insert into mfxuacct
select m_h_date2,trim(cif_number) cif_number,trim(mfx_trans_no) mfx_trans_no,trim(ref_number) ref_number,trim(if_id) if_id,trim(branch_code) branch_code,
trans_date,trim(trans_type) trans_type,amount,trim(currency1) currency1,trim(currency2) currency2,trim(pending_status) pending_status,
substr(trim(trans_type_desc),1,50) trans_type_desc,(case when trim(buy_sell)='BUY' THEN 'B' else 'S' end) buy_sell,trim(fd_section) fd_section,
null curr_code,null eqvt_curr_code,null fc_amt,null fc2_amt
from (select a.*,row_number() over (partition by a.if_id order by (case when currency1||currency2 like '%INR%' then 99 else 1 end)) rn
from ggtrreps.NOT_ACCOUNTED_DATE a where m_h_date2=p_repdt)
where rn=1;
v_rcount:=SQL%ROWCOUNT;
commit;
merge into mfxuacct a using
(select trans_ref_code,curr_code,eqvt_curr_code,fc_amt,fc2_amt from
(select a.trans_ref_code,a.curr_code,a.eqvt_curr_code,a.fc_amt,a.fc2_amt,row_number() over (partition by a.trans_ref_code,a.curr_code order by a.fc2_amt desc) rn
from ggtrreps.transaction a,mfxuacct b
where b.report_date=p_repdt and trans_ref_code in (select if_id from mfxuacct where report_date=p_repdt)
and a.trans_ref_code=b.if_id ) where rn=1) b
on (a.report_date=p_repdt and a.if_id=b.trans_ref_code and a.currency1=b.curr_code and a.currency2=b.eqvt_curr_code and abs(a.amount)=abs(b.fc_amt))
when matched then update set
a.curr_code=b.curr_code, a.eqvt_curr_code=b.eqvt_curr_code, a.fc_amt=b.fc_amt, a.fc2_amt=b.fc2_amt;
commit;
merge into mfxuacct a using
(select trans_ref_code,curr_code,eqvt_curr_code,fc_amt,fc2_amt from
(select a.trans_ref_code,a.curr_code,a.eqvt_curr_code,a.fc_amt,a.fc2_amt,row_number() over (partition by a.trans_ref_code,a.curr_code order by a.fc2_amt desc) rn
from ggtrreps.transaction a,mfxuacct b
where b.report_date=p_repdt and trans_ref_code in (select if_id from mfxuacct where report_date=p_repdt)
and a.trans_ref_code=b.if_id ) where rn=1) b
on (a.report_date=p_repdt and a.if_id=b.trans_ref_code and a.currency1=b.eqvt_curr_code and a.currency2=b.curr_code and abs(a.amount)=abs(b.fc2_amt))
when matched then update set
a.curr_code=b.eqvt_curr_code, a.eqvt_curr_code=b.curr_code, a.fc_amt=b.fc2_amt, a.fc2_amt=b.fc_amt;
commit;
merge into mfxuacct a using
(with tt as
(select trans_no,trans_ref_code,curr_code,eqvt_curr_code,fc_amt,fc2_amt,currency1,currency2,amount from
(select a.trans_no,a.trans_ref_code,a.curr_code,a.eqvt_curr_code,a.fc_amt,a.fc2_amt,b.currency1,b.currency2,b.amount,
row_number() over (partition by a.trans_ref_code,a.curr_code order by a.fc2_amt desc) rn
from ggtrreps.transaction a,mfxuacct b
where b.report_date=p_repdt and trans_ref_code in (select if_id from mfxuacct where report_date=p_repdt)
and a.trans_ref_code=b.if_id ) where rn=1)
select a.trans_no,a.trans_ref_code,b.curr_code,b.eqvt_curr_code,b.fc_amt,b.fc2_amt from tt a,
(select EXT_REF_NO,curr_code,eqvt_curr_code,sum(nvl(fc_amt,0)) fc_amt,sum(nvl(fc2_amt,0)) fc2_amt
from ggtrreps.transaction where EXT_REF_NO in (select trans_no from tt )
group by EXT_REF_NO,curr_code,eqvt_curr_code) b
where a.trans_no=b.ext_ref_no
and a.currency1=b.curr_code and a.currency2=b.eqvt_curr_code and abs(a.fc_amt)=abs(b.fc_amt)) b
on (a.report_date=p_repdt and a.if_id=b.trans_ref_code)
when matched then update set a.curr_code=b.curr_code, a.eqvt_curr_code=b.eqvt_curr_code, a.fc_amt=b.fc_amt, a.fc2_amt=b.fc2_amt;
commit;
if nvl(v_rcount,0)>0 then
update repm set report_date=p_repdt where report_id='RM0078';
commit;
end if;
merge into SULOG a using (select 'MFX' dsource, p_repdt repdt,'pkg_upd_from_source.not_accounted' procname, 'SUCCESS' fstat from dual) b
on (a.source=b.dsource and a.report_date=b.repdt and a.PROCEDURE_NAME=b.procname)
when matched then update set a.run_date=sysdate, a.status=b.fstat, a.NO_OF_RECS=v_rcount,
a.RUN_STARTTIME=starting_time,a.RUN_TIME=(sysdate-starting_time) * 86400
when not matched then insert values (b.dsource, b.repdt, b.procname,sysdate,b.fstat,v_rcount,
starting_time,(sysdate-starting_time) * 86400);
commit;
exception
when others then
dbms_output.put_line(sqlerrm);
merge into SULOG a using (select 'MFX' dsource, p_repdt repdt,'pkg_upd_from_source.not_accounted' procname, 'FAILED' fstat from dual) b
on (a.source=b.dsource and a.report_date=b.repdt and a.PROCEDURE_NAME=b.procname)
when matched then update set a.run_date=sysdate, a.status=b.fstat, a.NO_OF_RECS=v_rcount,
a.RUN_STARTTIME=starting_time,a.RUN_TIME=(sysdate-starting_time) * 86400
when not matched then insert values (b.dsource, b.repdt, b.procname,sysdate,b.fstat,v_rcount,
starting_time,(sysdate-starting_time) * 86400);
commit;
end not_accounted;
procedure ccilnov (p_repdt date, p_result out number) is
v_cnt number;
v_cnt1 number;
v_cnt2 number;
v_rcount number;
starting_time date:=sysdate;
begin
select count(*) into v_cnt from CCILNOV where report_date=p_repdt;
if nvl(v_cnt,0)>0 then
delete from CCILNOV where report_date=p_repdt;
end if;
insert into CCILNOV
select
INSERTION_DATE report_date,
(case when trim(TRADE_TYPE) is null then 'FXFWD' else 'FXSEGMENT' end) file_type,
trim(trn_ref) trn_ref,trim(TRN_ID_CCIL) TRN_ID_CCIL,TRN_DATE,substr(bs_usd,1,1) buy_sell,
trim(CNTP_ID) CNTP_ID,trim(CNTP_NAME) CNTP_NAME, AMT_USD,RATE,AMT_INR, null date_report,
DATE_MATCH, DATE_ACCEPT, DATE_SETTL, trim(TRN_STATUS) TRN_STATUS, trim(TRADE_TYPE) TRADE_TYPE,
null MX_REFERENCE, null MX_REPORTDATE
from ggtrreps.ccil_deal_data where INSERTION_DATE=p_repdt;
v_rcount:=SQL%ROWCOUNT;
commit;
select count(*) into v_cnt1 from CCILNOV where file_type='FXFWD' and report_date=p_repdt;
select count(*) into v_cnt2 from CCILNOV where file_type='FXSEGMENT' and report_date=p_repdt;
if nvl(v_cnt1,0)>0 and nvl(v_cnt2,0)>0 then
merge into SULOG a using (select 'CCIL' dsource, p_repdt repdt,'pkg_upd_from_source.ccilnov' procname, 'SUCCESS' fstat from dual) b
on (a.source=b.dsource and a.report_date=b.repdt and a.PROCEDURE_NAME=b.procname)
when matched then update set a.run_date=sysdate, a.status=b.fstat, a.NO_OF_RECS=v_rcount,
a.RUN_STARTTIME=starting_time,a.RUN_TIME=(sysdate-starting_time) * 86400
when not matched then insert values (b.dsource, b.repdt, b.procname,sysdate,b.fstat,v_rcount,
starting_time,(sysdate-starting_time) * 86400);
commit;
else
merge into SULOG a using (select 'CCIL' dsource, p_repdt repdt,'pkg_upd_from_source.ccilnov' procname, 'PRE-REQ FAILED' fstat from dual) b
on (a.source=b.dsource and a.report_date=b.repdt and a.PROCEDURE_NAME=b.procname)
when matched then update set a.run_date=sysdate, a.status=b.fstat, a.NO_OF_RECS=v_rcount,
a.RUN_STARTTIME=starting_time,a.RUN_TIME=(sysdate-starting_time) * 86400
when not matched then insert values (b.dsource, b.repdt, b.procname,sysdate,b.fstat,v_rcount,
starting_time,(sysdate-starting_time) * 86400);
commit;
end if;
exception
when others then
dbms_output.put_line(sqlerrm);
merge into SULOG a using (select 'CCIL' dsource, p_repdt repdt,'pkg_upd_from_source.ccilnov' procname, 'FAILED' fstat from dual) b
on (a.source=b.dsource and a.report_date=b.repdt and a.PROCEDURE_NAME=b.procname)
when matched then update set a.run_date=sysdate, a.status=b.fstat, a.NO_OF_RECS=v_rcount,
a.RUN_STARTTIME=starting_time,a.RUN_TIME=(sysdate-starting_time) * 86400
when not matched then insert values (b.dsource, b.repdt, b.procname,sysdate,b.fstat,v_rcount,
starting_time,(sysdate-starting_time) * 86400);
commit;
end ccilnov;
procedure stop_loss_summ (p_repdt date, p_result out number) is
v_cnt number;
v_cnt1 number;
v_cnt2 number;
v_rcount number;
starting_time date:=sysdate;
begin
select count(*) into v_cnt from sulog where report_date=p_repdt and procedure_name in ('pkg_upd_from_source.fx_siml_pl')
and status='SUCCESS' and nvl(no_of_recs,0)>0;
if nvl(v_cnt,0)>0 then
delete from SLSUMM where report_date=p_repdt;
insert into SLSUMM
select report_date,trim(M_PORTFOLIO) M_PORTFOLIO,
(case when M_INSTRUMENT like '%USD/INR%' or M_INSTRUMENT like '%INR/USD%' then 'USD/INR' else 'CC' end) bucket,
sum(nvl(M_P_L_LOCA1,0)) PL_USD,SUM(NVL(M_P_L_LOCAL,0)) PL_INR,
sum(case when M_INSTRUMENT not like '%USD/INR%' and M_INSTRUMENT not like '%INR/USD%' then nvl(M_P_L_LOCA1,0) else nvl(M_P_L_LOCAL,0) end) total_amt
from fxpl where report_date=p_repdt and category='FX_SIM_PL' and
M_PORTFOLIO not like '%IMP%'
--and m_portfolio in (select folder_name from trname)
group by report_date,M_PORTFOLIO,(case when M_INSTRUMENT like '%USD/INR%' or M_INSTRUMENT like '%INR/USD%' then 'USD/INR' else 'CC' end)
order by report_date,m_portfolio,bucket;
v_rcount:=SQL%ROWCOUNT;
commit;
delete from slsumm where
trim(to_char(report_date,'DAY'))='SUNDAY' or trim(to_char(report_date,'DDMM')) in ('2601','1508','0210','2512')
or report_date in (select M_DATE from ggtrreps.CAL_HOL_DBF where m_cal_label like '%BMB%') or
trim(to_char(report_date,'DAY'))='SATURDAY' ;
--UPDATE repm set report_date=p_repdt where report_id='';
--commit;
merge into SULOG a using (select 'CCIL' dsource, p_repdt repdt,'pkg_upd_from_source.stop_loss_summ' procname, 'SUCCESS' fstat from dual) b
on (a.source=b.dsource and a.report_date=b.repdt and a.PROCEDURE_NAME=b.procname)
when matched then update set a.run_date=sysdate, a.status=b.fstat, a.NO_OF_RECS=v_rcount,
a.RUN_STARTTIME=starting_time,a.RUN_TIME=(sysdate-starting_time) * 86400
when not matched then insert values (b.dsource, b.repdt, b.procname,sysdate,b.fstat,v_rcount,
starting_time,(sysdate-starting_time) * 86400);
commit;
else
merge into SULOG a using (select 'MUREX' dsource, p_repdt repdt,'pkg_upd_from_source.stop_loss_summ' procname, 'PRE-REQ FAILED' fstat from dual) b
on (a.source=b.dsource and a.report_date=b.repdt and a.PROCEDURE_NAME=b.procname)
when matched then update set a.run_date=sysdate, a.status=b.fstat, a.NO_OF_RECS=v_rcount,
a.RUN_STARTTIME=starting_time,a.RUN_TIME=(sysdate-starting_time) * 86400
when not matched then insert values (b.dsource, b.repdt, b.procname,sysdate,b.fstat,v_rcount,
starting_time,(sysdate-starting_time) * 86400);
commit;
end if;
exception
when others then
dbms_output.put_line(sqlerrm);
merge into SULOG a using (select 'MUREX' dsource, p_repdt repdt,'pkg_upd_from_source.stop_loss_summ' procname, 'FAILED' fstat from dual) b
on (a.source=b.dsource and a.report_date=b.repdt and a.PROCEDURE_NAME=b.procname)
when matched then update set a.run_date=sysdate, a.status=b.fstat, a.NO_OF_RECS=v_rcount,
a.RUN_STARTTIME=starting_time,a.RUN_TIME=(sysdate-starting_time) * 86400
when not matched then insert values (b.dsource, b.repdt, b.procname,sysdate,b.fstat,v_rcount,
starting_time,(sysdate-starting_time) * 86400);
commit;
end stop_loss_summ;
procedure nrm_nostro (p_repdt date, p_result out number) is
-- dependency - balances
-- updates - tlm_nostro
-- frequency - daily
v_rcount number;
v_cnt number;
v_no number;
v_repdt date:=p_repdt;
starting_time date:=sysdate;
begin
p_result:=0;
if trunc(p_repdt)-trunc(p_repdt,'IW')=6 and trunc(sysdate)>p_repdt and to_number(to_char(sysdate,'HH24'))>18 then
v_no:=1;
select max(report_date) into v_repdt from tlm_nostro where report_date<=p_repdt;
elsif trunc(p_repdt)-trunc(p_repdt,'IW')=6 then
v_no:=0;
else
v_no:=1;
end if;
select count(*) into v_cnt from ggtrreps.balances where latest_balance_date=v_repdt;
--if nvl(v_cnt,0)>230 and v_no=1 then
if v_cnt>0 and v_no=1 then
delete from tlm_nostro where report_date=p_repdt;
commit;
insert into tlm_nostro (report_date,crcdcode,currency,short_code,subacno,stmt_date,clbal,mid_rate,usd_amount)
with rdt as
(select max(latest_balance_date) repdt from ggtrreps.balances where latest_balance_date=v_repdt),
rrt as
(SELECT rate v_usdrate FROM rrate where report_date=v_repdt AND CURRency='USD')
--
select p_repdt rdt,BANK_CODE,a.currency,bank_code short_code,acc_identifier subacno,latest_balance_date stmt_date,LBD_LS_CLOSING_BALANCE,
(case when a.currency='USD' then 1 else c.rrate end) usd_rate,
nvl(LBD_LS_CLOSING_BALANCE,0) * (case when a.currency='USD' then 1 else nvl(c.rrate,0) end) usd_amt
from
ggtrreps.balances a,rdt b,
(SELECT currency,rate,(case when currency in ('JPY','KES','IDR','LKR','PKR','IRR','BDT','NPR','NGN','VND','LBP','TZS','UGX')
and nvl(rate,0)>1 then nvl(rate,0)/100 else nvl(rate,0) end)/v_usdrate rrate
FROM rrate,rrt where report_date=v_repdt AND CURRency!='USD') c
where a.latest_balance_date=b.repdt and a.currency=c.currency(+);
v_rcount:=SQL%ROWCOUNT;
commit;
dbms_output.put_line('stage 4');
merge into nostgpb a using
(select report_date,
sum(case when currency='USD' then nvl(usd_amount,0) else 0 end)/1000000 usd_amt,
sum(case when currency!='USD' then nvl(usd_amount,0) else 0 end)/1000000 mfc_amt
from tlm_nostro where report_date=p_repdt
group by report_date) b
on (a.report_date=p_repdt and a.report_date=b.report_date)
--when matched then update set a.NOSTRO_USD=b.usd_amt, a.NOSTRO_MFC=b.mfc_amt
when not matched then insert values (b.report_date,b.usd_amt,b.mfc_amt,null,null,null,null);
commit;
dbms_output.put_line('stage 5');
if nvl(v_rcount,0)>0 then
update repm set report_date=p_repdt where report_id='RR0006';
commit;
end if;

merge into SULOG a using (select 'MUREX' dsource, p_repdt repdt,'pkg_upd_from_source.nrm_nostro' procname, 'SUCCESS' fstat from dual) b
on (a.source=b.dsource and a.report_date=b.repdt and a.PROCEDURE_NAME=b.procname)
when matched then update set a.run_date=sysdate, a.status=b.fstat, a.NO_OF_RECS=v_rcount,
a.RUN_STARTTIME=starting_time,a.RUN_TIME=(sysdate-starting_time) * 86400
when not matched then insert values (b.dsource, b.repdt, b.procname,sysdate,b.fstat,v_rcount,
starting_time,(sysdate-starting_time) * 86400);
commit;
dbms_output.put_line('Completed Successfully');
else
merge into SULOG a using (select 'MUREX' dsource, p_repdt repdt,'pkg_upd_from_source.nrm_nostro' procname, 'PRE-REQ FAILED' fstat from dual) b
on (a.source=b.dsource and a.report_date=b.repdt and a.PROCEDURE_NAME=b.procname)
when matched then update set a.run_date=sysdate, a.status=b.fstat, a.NO_OF_RECS=v_rcount,
a.RUN_STARTTIME=starting_time,a.RUN_TIME=(sysdate-starting_time) * 86400
when not matched then insert values (b.dsource, b.repdt, b.procname,sysdate,b.fstat,v_rcount,
starting_time,(sysdate-starting_time) * 86400);
commit;
dbms_output.put_line('checks failed');
end if;
p_result:=1;
exception
when others then
dbms_output.put_line(sqlerrm);
merge into SULOG a using (select 'MUREX' dsource, p_repdt repdt,'pkg_upd_from_source.nrm_nostro' procname, 'PRE-REQ FAILED' fstat from dual) b
on (a.source=b.dsource and a.report_date=b.repdt and a.PROCEDURE_NAME=b.procname)
when matched then update set a.run_date=sysdate, a.status=b.fstat, a.NO_OF_RECS=v_rcount,
a.RUN_STARTTIME=starting_time,a.RUN_TIME=(sysdate-starting_time) * 86400
when not matched then insert values (b.dsource, b.repdt, b.procname,sysdate,b.fstat,v_rcount,
starting_time,(sysdate-starting_time) * 86400);
commit;
dbms_output.put_line('Procedure failed');
p_result:=0;
end nrm_nostro;
procedure nrm_nostro_daily is
begin
insert into nrm_balances select a.*,sysdate from ggtrreps.balances a;
commit;
exception
when others then
dbms_output.put_line(sqlerrm);
end nrm_nostro_daily;
procedure ccdp_update_stat is
v_repdt date:=trunc(sysdate-2);
v_repdt1 date;
v_cnt number;
v_tstr varchar2(132);
v_filenm varchar2(50);
v_fileh utl_file.file_type;
starting_time date:=sysdate;
begin
select count(*) into v_cnt from
(select * from ggtrreps.CCDP_STAMPED_RECORDS where trunc(as_on_date)=v_repdt
union all
select * from ggtrreps.CCDP_STAMPED_RECORDS_BACKUP where trunc(as_on_date)=v_repdt);
if nvl(v_cnt,0)>0 then
select min(created_date) into v_repdt1 from
(select * from ggtrreps.CCDP_STAMPED_RECORDS where trunc(as_on_date)=v_repdt
union all
select * from ggtrreps.CCDP_STAMPED_RECORDS_BACKUP where trunc(as_on_date)=v_repdt);
else
v_repdt1:=sysdate+1;
end if;
v_filenm:='CCDP_STAT_'||trim(to_char(v_repdt,'YYYYMMDD'))||'.csv';
v_fileh:=utl_file.fopen('DIR_TRREPS',v_filenm,'w');
utl_file.put_line(v_fileh,'CCDP_UPDATE_STATUS');
utl_file.put_line(v_fileh,to_char(v_repdt1,'DD-MON-YYYY HH24:MI:SS'));
utl_file.fclose(v_fileh);
if v_cnt>0 then
insert into imail select cf_seq.nextval,sysdate created_date, sysdate+1 expiry_date,
'murex.portal@sbi.co.in' from_mail, 'siva.koppisetty@sbi.co.in' to_mail,
'ssprakash@sbi.co.in, reports.ittss@sbi.co.in' cc_mail,'siva.koppisetty@sbi.co.in' bcc_mail,
'CCDP WRITE BACK STATUS - '||to_char(v_repdt,'DD-MON-YYYY') mail_subject,
'Dear Sir,<br><br>CCDP WRITE BACK STATUS<br><br>Reports Team,<br>GITC, BELAPUR' mail_body,
bloader(v_filenm) mail_attachment,'CSV' attach_type, 'SYSTEM' mail_authby, sysdate mail_authon, 'A' mail_authflag,
null mail_senton, 'T' sent_flag, null sent_remarks,null batch_sequence,v_filenm file_name
from dual;
commit;
else
insert into imail select cf_seq.nextval,sysdate created_date, sysdate+1 expiry_date,
'murex.portal@sbi.co.in' from_mail, 'siva.koppisetty@sbi.co.in' to_mail,
'ssprakash@sbi.co.in, reports.ittss@sbi.co.in' cc_mail,'siva.koppisetty@sbi.co.in' bcc_mail,
'CCDP WRITE BACK STATUS - '||to_char(v_repdt,'DD-MON-YYYY') mail_subject,
'Dear Sir,<br><br>CCDP WRITE BACK STATUS - NOT AVAILABLE TILL NOW<br><br>Reports Team,<br>GITC, BELAPUR' mail_body,
bloader(v_filenm) mail_attachment,'CSV' attach_type, 'SYSTEM' mail_authby, sysdate mail_authon, 'A' mail_authflag,
null mail_senton, 'T' sent_flag, null sent_remarks,null batch_sequence,v_filenm file_name
from dual;
commit;
end if;
exception
when others then
dbms_output.put_line(sqlerrm);
end ccdp_update_stat;
end pkg_upd_from_source5;
/
