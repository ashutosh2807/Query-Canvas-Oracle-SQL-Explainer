 select ACCOUNT_NAME   ||'|'|| to_date    ||'|'|| sum_with_holidays   ||'|'|| avg_with_holidays   ||'|'|| DAYS , sum_with_holidays
from
(
select ACCOUNT_NAME,to_char(min(d),'DD-MON-YYYY') from_date,to_char(max(d),'YYYY-MM-DD') to_date,sum(nvl(old_mt,0)) sum_without_holidays,cast(avg(OLD_MT) as number(20,2)) avg_without_holidays,
      sum(nvl(net_amt,0)) sum_with_holidays,cast(avg(NET_AMT) as number(20,2)) avg_with_holidays, max(d) - to_date('01-Apr-2023') days from
      (SELECT ACCOUNT_NAME, d, NET_AMT OLD_MT,  LAST_VALUE(NET_AMT IGNORE NULLS) OVER (PARTITION BY ACCOUNT_NAME ORDER BY d) NET_AMT
      from
      (
      SELECT ACCOUNT_NAME,CREDIT_AMT,DEBIT_AMT,NET_AMT,v1.d
      FROM trreps.mxwkly v2 PARTITION BY (ACCOUNT_NAME)
      RIGHT OUTER JOIN
      (SELECT (case when to_char(to_date('01-Apr-2023'), 'fmDay') = 'Sunday' then to_date('01-Apr-2023') - 2
      else to_date('01-Apr-2023') - 1 end) + rownum AS d FROM all_objects
      WHERE (case when to_char(to_date('01-Apr-2023'), 'fmDay') = 'Sunday' then to_date('01-Apr-2023') - 2
          else to_date('01-Apr-2023') - 1 end) + rownum <= p_date) v1
      ON (v1.d = v2.report_date)   join (select MX_ACC_NAME from trreps.mxbgl where mx_type='FIMM') v3
      on (v2.account_name=v3.MX_ACC_NAME)
      ))
      group by ACCOUNT_NAME order by 1
      );